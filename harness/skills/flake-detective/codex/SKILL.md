---
name: flake-detective
description: Reproduces intermittent pytest failures. Use for flaky tests, xdist ordering or a test that fails only in CI.
---

# Flake Detective in Codex

Follow `~/.claude/skills/flake-detective/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Resolve the playbook, taxonomy, fix patterns and scripts in the shared skill directory.
Compare the same test under the failing and control conditions. Record seeds, workers,
repeats and failure counts. One successful retry does not establish a fix.

Keep this installation personal. For a requested multi-user distribution, package the
shared skill as a Codex plugin instead of editing the deployed files.
