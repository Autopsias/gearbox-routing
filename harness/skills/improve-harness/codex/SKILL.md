---
name: improve-harness
description: Reviews a Codex conversation for improvements to instructions and skills. Use for /improve or a Gearbox retrospective, outside the your-vault vault workflow.
---

# Improve Harness in Codex

## Automatic focused closeout — check before anything else

When substantive work ends or a correction changes course (with or without a hook), run the automatic focused branch BEFORE Load Learnings, Scope Selection, or any historical check (including `~/.gearbox-state/improve/standing-default-classes.json`):

- Pass explicit current-task scope (`Current conversation only`) so automated paths produce zero `improve-scope` prompts.
- Follow `~/.claude/references/improve/targeted.md` directly. Pass the evaluator JSON from `codex/global-instructions.md` if `improve_focus.py` already ran for this `(task_id, revision)` (do not re-run `improve_focus.py`), or run `python3 ~/.claude/scripts/improve_focus.py` once when no result exists yet, and consume its JSON output (ignore legacy closeout notices for that task).
- Honor the `observation_only` default stage until operator-authorized activation (`python3 ~/.claude/scripts/improve_evidence.py activate --client codex --operator <name>`). Respect kill switches (`IMPROVE_NUDGE=off`, `~/.gearbox-state/improve/DISABLED`, or disabled `improve-harness` in `~/.codex/config.toml`).
- Read only the current task result, trusted policy, and matching private local observations. Bypass full-scan, your-vault/vault aliases, personal memory, approval, history, shared ledger, learnings writers, and `~/.gearbox-state/improve/last-full-scope`. Start no child agent or additional model. Prefer an in-scope fix to the current work, and stay quiet when clean.

## Explicit manual retrospective

At explicit Codex `$improve-harness` entry (unless a kill switch is active), record the manual start separately for `codex` (skip the Claude-only manual counter in `SKILL.md`) without invoking `improve_focus.py`, starting a focused review, or changing scope selection:
`python3 -c "import os, sys; from pathlib import Path; sys.path.insert(0, str(Path.home()/'.claude/scripts')); import improve_evidence as ie; ie.record_rollout_event(ie.PrivateEvidenceStore(Path(os.environ.get('IMPROVE_EVIDENCE_STORE') or ie.DEFAULT_STORE_ROOT)), 'codex', event_kind='manual_start')"`

Follow `~/.claude/skills/improve/SKILL.md` with the requested arguments.
Resolve relative files beside that source. Apply the Codex instructions below.

Use the requested scope (preserving user scope selection on manual runs). Review the conversation first. Present the findings in one numbered list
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
