---
name: myusage-self-assessment
description: Reviews Codex usage across sessions. Use for “assess my Codex usage” or “mine my sessions” to improve the setup.
---

# Myusage Self Assessment in Codex

Follow `~/.claude/skills/myusage-self-assessment/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` for the requested window.
Group by `session_meta.payload.cwd` and session ID. Use
`python3 ~/.claude/scripts/improve_digest.py INPUT OUTPUT` with a private temporary
output per session. Count owner turns, recurring requests and tool errors from these
summaries. Check examples against the source before drawing conclusions.

Supplement with `~/.codex/history.jsonl` when available. Deduplicate by session and prompt.
The shared Claude digest expects a different format. Keep any Claude results separate.
Report missing sessions and truncated samples. Use the shared evidence and reporting steps.
