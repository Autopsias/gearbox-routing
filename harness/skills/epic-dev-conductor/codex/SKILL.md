---
name: epic-dev-conductor
description: Conducts a sequence of BMAD epics under project policy. Use to run a multi-epic build with $epic-dev.
---

# Epic Dev Conductor in Codex

Follow `~/.claude/skills/epic-dev-conductor/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use the project’s `AGENTS.md` and `.codex/` registries first. Use legacy project instructions
only for missing policy. Read `REFERENCE.md` from the shared skill directory when needed.
Pass the selected epic, flags and project policy to `$epic-dev`.

Run locally unless delegation is authorized. Resolve project skills in the target checkout.
Stop at an unmet gate. An unavailable project skill cannot count as a completed phase.
