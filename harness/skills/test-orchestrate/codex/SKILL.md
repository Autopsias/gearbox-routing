---
name: test-orchestrate
description: Investigates and fixes failing tests. Use for “fix tests” or a specific failed test run.
---

# Test Orchestrate in Codex

Follow `~/.claude/commands/test-orchestrate.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Inspect the project’s `AGENTS.md`, test configuration and failing output directly if
the shared discovery script is absent. Preserve the supplied scope and run the failed tests again.
For browser failures, inspect the trace and screenshots when available.

Work locally unless delegation is authorized. For authorized general-purpose work, use `worker`.
Skip Claude model aliases. Preserve the shared report format and list skipped tests separately.

## Local Route Resolution & Check Order (`[choose-02:test-diagnosis:codex]`)

Where `~/.claude/scripts/skill_routes.py` exists, resolve `test-diagnosis` through `scripts/skill_routes.py` (`resolve_route`, `select_allowed_checks`, `run_test_workflow`; policy in `references/skill-routes.json`, rules in `references/skill-routing.md`):
- Reserve once per `(task_id, action_id, evidence_revision)` via `ReservationLedger` before running checks; skip duplicate events without repeating work.
- Share parent time, usage, and retry limits via `ExecutionBudget`; NEVER retry an uncertain side effect.
- Execute checks in resolved order: deterministic failures run `narrow_repro` first; divergent results on the same revision permit bounded `flake-detective` investigation; shared changes widen testing (`widened_suite`); `required_suite` ALWAYS runs.
- Diagnosis NEVER auto-shifts to commit, publication, or model escalation.
- Record `requested`, `selected`, `executed`, `skipped`, `failed`, and `verified` as distinct outcomes, and use `compare_failure_report_orders` for bounded read-only inspection of saved, permitted failure reports.
