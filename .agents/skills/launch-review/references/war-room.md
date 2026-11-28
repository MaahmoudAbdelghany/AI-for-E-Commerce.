# War-Room Units for the Launch Review (optional)

Uses the `devils-advocate` skill (`.agents/skills/devils-advocate/SKILL.md`, or the global copy) to think adversarially at key points of the review. War-room units follow the same step-by-step protocol as every other unit: **one unit per turn, then stop**.

## Core rules
1. **Optional and offered.** Before each war-room point, the agent offers the unit with a recommendation (run / skip and why). Skipping is marked ⏭️ with the reason and **never affects the verdict** (it is not part of the NO-GO rule for Steps 1, 4, 5, 6).
2. **Hypotheses, not findings.** A war room is a language-model debate, not evidence. Its output goes to the report's **War-Room Hypotheses** table with IDs `H-01`, `H-02`, …. A hypothesis becomes an official finding (`F-xx`, with severity) **only after** it is confirmed by real evidence: a command output, a test, a probe, a metric, or a cited `file:line`. Unconfirmed hypotheses never change a score.
3. **No live actions.** War-room units are [A] only: reading files and debating. Any live check they suggest is scheduled into the matching [A+] unit and needs the normal spend approval.
4. **Inputs from disk.** Feed the RC commit, `mission.md`, `tech.md`, `system-design.md`, PROFILE "Launch Review", and the current report (scorecard, findings) — never chat memory.
5. **Save the dialogue** to `evidence/war-room-<unit>.md`, and the Maestro's final answer at the end of that file.

## The war-room units

| Unit | Runs | Debate goal | Output used by |
|:---|:---|:---|:---|
| **0.W** Launch type | After Step 0 preconditions, before choosing the launch type is final | Which launch type (closed beta / one market / full public) fits the real risk, cost, and readiness? | Step 0 launch-type answer (human decides) |
| **3.W** Scenarios | Before 3.1 | Missing real-user journeys, worst-case interpretations by the Clueless User, edge cases per market/language/dialect | Extra rows proposed for the 3.1 scenario script |
| **5.W** Attacks | Before 5.1 | Attack ideas: prompt injection (each language, hidden in catalog/review text), session/tenant leaks, PII/payment leaks, rate-limit bypass, bidi/control characters | Extra probes proposed for Step 5 |
| **8.W** Cost | Before Step 8 | Unbounded spend paths: retries, loops, cache misses, abusive users, fallback storms, missing caps | Checks added to Step 8 |
| **11.W** Verdict | After findings are classified, before presenting the verdict | Attack the draft verdict, every accepted risk and its compensating control, and the soft-launch plan and watch list | Revised verdict draft / risks / plan, shown to the human |
| **12.W** Fix plan | Only on NO-GO, before converting findings to work | Best order and grouping of fixes, smallest path to a Re-check GO | Proposal for `sdd-replan` mode B / backlog items |

## Maestro output required in every unit
- Final recommendation (clean and actionable).
- New hypotheses, each with: area, why it matters, and **the exact check that would confirm or refute it** (command, probe, file to read).
- What was rejected and why.

## At the stop
Report: hypotheses added (count + IDs), what is proposed to change in the next unit (extra scenarios, probes, cost checks, verdict changes), and wait for approval. Never edit the verdict, risks, or plan without the human's approval.
