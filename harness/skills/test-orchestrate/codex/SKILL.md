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
