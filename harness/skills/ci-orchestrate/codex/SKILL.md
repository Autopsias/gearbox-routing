---
name: ci-orchestrate
description: Diagnoses failing CI checks and verifies fixes. Use for “fix CI” or a failing pipeline on a specified branch.
---

# CI Orchestrate in Codex

Follow `~/.claude/commands/ci-orchestrate.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Check the requested revision and read the failed job logs. Use the project’s `AGENTS.md`,
`.codex/rules/` and build files for discovery if the shared discovery script is absent.
Reproduce the failure before editing. Run the affected checks again and preserve the
`findings-contract/v1` report.

Work locally unless delegation is authorized. Use available specialists only for their own categories.
A missing job log is a gap in evidence. A successful retry alone cannot identify the cause.
