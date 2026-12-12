---
name: code-quality
description: Checks file size, function length and complexity. Use for a code quality scan or a requested quality refactor.
---

# Code Quality in Codex

Follow `~/.claude/commands/code-quality.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use the project’s checks first. Resolve Gearbox checkers under `~/.claude/scripts/quality/`,
including `check_function_lengths.py`. The Codex installation does not supply these scripts.
Keep the requested scan or repair mode. Run locally unless delegation is authorized.

Verify findings against the actual files. Report missing checkers and their coverage separately.
