---
name: ship-tail
description: Runs the explicit $ship-tail workflow from tests through commit, push, pull request and checks. Use --dry-run to preview the stages.
---

# Finish a change

Use only on an explicit request. Read `~/.claude/commands/ship-tail.md` for the stages,
flags, intent handling, retry limits and final report. Apply these Codex instructions
when the shared command uses Claude tools.

- [ ] Confirm scope and branch. Honor `--dry-run` before making any change.
  Prefer `AGENTS.md` and project `.codex/` instructions. Use legacy guidance as a fallback.
- [ ] Invoke `$test-orchestrate` with `--no-chain` and the supplied intent unless `--skip-tests` applies.
  Run checks locally unless delegation is authorized.
- [ ] Before the commit, apply the shared verification step to code changes.
  In Codex, prefer `.agents/skills/verify/SKILL.md` and fall back to `.claude/skills/verify/SKILL.md`.
  If both exist, run the first one. Report the selected path or why verification did not run.
- [ ] Invoke `$commit-orchestrate` with `--no-chain` and the supplied intent.
  Preserve the existing Git hooks and inspect their output.
- [ ] Use `$pr` for the pull request unless `--no-pr` applies. Pass the private intent file as specified.
- [ ] Skip the check loop and merge for `--no-pr` or `--no-ci`.
  Otherwise read `~/.claude/references/ship-tail/ci-loop.md`.
  Follow its rules for the pushed commit and failed checks. Use `$ci-orchestrate` for repairs.
  For a long command, keep the shell session ID and read its remaining output until it ends.
- [ ] Only after every check passes for that commit, run `python3 ~/.claude/scripts/merge_when_green.py <pr-url>`.
  An uncertain check or a failed helper leaves the pull request open. Report the reason.
  After a merge, follow the helper’s instructions for updating the checkout.
  Deploy merged Gearbox changes immediately. Apps and releases require an explicit request.

## Gotcha

On 2026-12-12 the local copy stopped at green checks. Use the shared command and its current
check procedure together. Report a merge only after confirming the pull request state.
