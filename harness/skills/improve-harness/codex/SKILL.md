---
name: improve-harness
description: Reviews a Codex conversation for improvements to instructions and skills. Use for /improve or a Gearbox retrospective, outside the your-vault vault workflow.
---

# Improve Harness in Codex

Follow `~/.claude/skills/improve/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use the requested scope. Review the conversation first. Present the findings in one numbered list
with one decision for the set. Do not apply a suggestion until the user selects it.

- Check `AGENTS.md`, the project’s `.codex/` instructions and the relevant Codex settings.
  Read `~/.codex/improve-learnings.md` if present, with `~/.claude/improve-learnings.md` as fallback.
- For historical scope, select recent `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` files
  by `session_meta.payload.cwd`. Use `python3 ~/.claude/scripts/improve_digest.py INPUT OUTPUT`
  with a private temporary output per session. Check user feedback against the conversation.
  Keep evidence from other clients separate. Report unreadable or excluded sessions.
- If historical evidence is insufficient, report the reduced scope and skip the full-scope stamp.
  A Claude-only scan cannot establish Codex history. Follow the shared stamp rules on success.

Keep permission changes separate. Get explicit approval before widening access.
