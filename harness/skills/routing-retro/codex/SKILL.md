---
name: routing-retro
description: Reviews model and effort choices against session evidence. Use for a routing retrospective or suspected misrouting.
---

# Routing Retro in Codex

Follow `~/.claude/skills/routing-retro/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use the shared scripts for the formats they support. For Codex, match rollout files in
`~/.codex/sessions/` by session ID and working directory. Check typed prompts in
`~/.codex/history.jsonl` by `session_id` when available. Include desktop prompts from
the rollout itself. Keep client cohorts separate and remove duplicate prompts.

Use recorded model and effort evidence. Leave missing values unknown. Report gaps
in coverage. A parser that skips Codex records cannot establish zero misroutes.
