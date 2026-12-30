# Learning capture (closes the loop into project memory)

## Contents
- [Memory maintenance (when capture touches existing memories)](#memory-maintenance-when-capture-touches-existing-memories)
- [Focused review handoff (automatic, separate from learning capture)](#focused-review-handoff-automatic-separate-from-learning-capture)

<!-- Adopted 2026-07-09 from the everyinc/compound-engineering-plugin gap review
     (ce-compound / ce-compound-refresh / ce-debug mechanisms, adapted to the
     project-memory conventions plan-harden Fork A already reads). -->

Loaded on demand — read this at the END of a run: on `complete`, and on a **terminal
halt** (`blocked`/`halted`, including a verify gate that exhausted `max_rework` or a
failed shipping step you are handing back to the operator).

plan-harden's Fork A reads project memory when hardening the NEXT plan — this pass is
the write side of that loop. It is orchestrator work (you), never a subagent's. Run it
ONCE per run.

1. **Gather candidates.** `learnings` arrays across `_closeouts/*.json`, plus
   the run's own history: verify reworks and their `feedback_file`s, halt
   causes, `degraded_from` substitutions, `run.ndjson` failure events.
2. **Generalizability gate.** Skip silently anything mechanical or one-off.
   Capture only lessons that would change how a future plan is *built* or
   *run*: a session-sizing or model-tier mistake, a repo landmine, an approach
   that had to be reverted, a gate that always fails for the same reason.
   Zero qualifying learnings ⇒ write nothing — no noise.
3. **Grounding rules.** Every code-behavior claim quotes `file:line`. Cite PR
   numbers over bare commit SHAs (rebase/squash rewrites SHAs). Phrase
   unmerged fixes as pending, not landed.
4. **Overlap check BEFORE writing.** Search the project memory directory
   (`~/.claude/projects/<cwd-slug>/memory/` — the same store plan-harden Fork A
   reads). An existing memory already covering the problem → **update it**
   rather than create a duplicate (two docs describing the same problem will
   inevitably drift apart). Moderate overlap → create new and name the
   consolidation candidate inside it. Then update the `MEMORY.md` index line
   per the memory conventions.
   **Same problem found again** → the note did not prevent the repeat. Still
   update the note, and also list the problem in the run's final report under
   'Remove the cause candidates': the note's name, the two occurrences, and the
   exact change that would make the mistake impossible (a check, a pinned
   default, a code change). Write the candidate line in the grammar of
   `references/improve/evidence-ledger.md` ("The candidate line"). If an open
   line for the same change exists, rewrite it with the new count (for example
   `(open, 3rd time)`), keeping any `started` mark, with the count after the mark:
   `(open, started <date>: <name>, 3rd time)`. If a closed line exists, or
   the change differs, add a new `Remove-the-cause candidate (open): <change> --
   <plan slug> <date>` line as the last line of the note, saying in it what the
   closed line said: a repeat is new evidence and the owner is asked again. 'Remove the cause' is defined in `skills/improve/SKILL.md` section 4a. Only
   propose; never apply a candidate outside the plan's scope without the owner's yes.

## Memory maintenance (when capture touches existing memories)

Five outcomes, in preference order: **Keep** (still accurate — no write) ·
**Update** (solution right, references drifted — fix in place) ·
**Consolidate** (2+ overlapping-but-correct memories — merge into one
canonical, delete the subsumed) · **Replace** (misleading, with a known better
successor — write the successor, delete the old) · **Delete** (problem gone,
no successor). Delete, don't archive — git history is the archive. Age alone
is never a stale signal; contradiction with current reality is a strong
Replace signal. If you find yourself rewriting a memory's solution, that is
Replace, not Update.

## Focused review handoff (automatic, separate from learning capture)

On plan `complete` (plan-level only; never `scope: session` or per-worker
closeouts) and on a **terminal halt** (`halted` or `blocked`, excluding
`replan` and `repair-start-pending`), `run.py plan` on both Claude and Codex
(`--harness codex`) invokes `skills/plan-execute/scripts/plan_improve_handoff.py`
to pass structured current-plan facts to the shared evaluator
(`scripts/improve_focus.py`, contract in `references/improve/targeted.md`).

- **Reused plan facts:** reads `_closeouts/*.json`, `_verify_state/*.json`,
  `run_state.json`, and `run.ndjson` (failure category, dated evidence, and
  verified recoveries) without starting a child agent or reviewing each worker
  separately.
- **Explicit current-task scope, zero prompts:** always passes
  `scope: "Current conversation only"` (`improve_scope_prompt: false`) so
  automatic paths produce zero `improve-scope` prompts.
- **Safety stops and protected halts stay in force:** a repeated technical stop
  may set `suggest_repair: true` as advisory output without clearing the stop
  (`halt_cleared: false`). Protected halts (policy/egress refusal,
  `LOCKED_CHECK_EDITED`, permission, authentication/credentials, human
  checkpoint/replan, indeterminate verifier, or safety rails) are never treated
  as technical retries and never cleared. No halt, permission, or review rule
  changes.
- **Strict isolation from learning capture and durable writers:** the learning
  capture pass above remains a separate pre-existing action operating on
  original plan inputs only. Automatic focused findings never enter the plan
  learning writer, project memory (`~/.claude/projects/<cwd-slug>/memory/`),
  full-scope history (`~/.gearbox-state/improve/last-full-scope`), shared ledger
  (`~/.claude/improve-ledger.json`), or approvals/promotion writers.
- **Reconciliation, non-hook fallback, opt-out, and manual bypass:**
  - Combined push, plan closeout, and ordinary completion sharing
    `(canonical_project, task_id, revision)` reconcile to one evaluation via
    atomic deduplication; duplicate delivery, retries after claim, and
    recreated sessions return `duplicate`.
  - Unavailability of the optional hook (`signal_seen: false`) uses the
    documented non-hook inline check (`inline_checked: true`). An explicit
    opt-out (`opt_out: true`, `IMPROVE_NUDGE=off`, `~/.gearbox-state/improve/DISABLED`,
    or disabled `improve-harness` in `~/.codex/config.toml`) stops immediately
    with no hook-only or inline fallback.
  - Selecting explicit manual mode (`PLAN_EXECUTE_IMPROVE_MODE=manual`,
    `/improve`, or `$improve-harness`) bypasses automatic review for that
    episode while preserving explicit historical review and its 30-day
    freshness reminder.
