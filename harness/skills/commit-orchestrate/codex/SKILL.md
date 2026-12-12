---
name: commit-orchestrate
description: Checks and commits the requested changes. Use for “commit this”, “quality commit” or “commit and push”. Use $ship-tail for an explicit request to run the full pull request workflow.
---

# Commit changes in Codex

Read `~/.claude/commands/commit-orchestrate.md` for the check sequence, intent handling,
message validation and output. Apply these Codex instructions where the command uses
Claude tools. Keep references relative to the shared command’s deployment under `~/.claude`.

- [ ] Confirm the requested files and any supplied message, intent or flags. Inspect staged and unstaged changes.
- [ ] Identify the repository instructions and project type once at the project root.

```bash
guide=none
if [ -f AGENTS.md ]; then guide=AGENTS.md
elif [ -f CLAUDE.md ]; then guide=CLAUDE.md
fi
project=""
if [ -f pyproject.toml ]; then project=python; fi
if [ -f package.json ]; then project="${project:+$project+}node"; fi
printf '%s %s\n' "$guide" "${project:-other}"
```

- [ ] Read the applicable instructions, including project `.codex/rules/` or legacy `.claude/rules/`.
  Use the project’s validation commands. Include both toolchains in a mixed project.
  Run checks locally unless delegation is authorized. Give any authorized specialists
  the same project context and intent. Inspect Playwright traces for browser failures.
- [ ] Stage only the requested files. Check the staged diff and run the project’s commit checks.
  When the repository has `domain-contract.json` at the root or in `.claude/`, run
  `python3 ~/.claude/scripts/ontology_cli.py check-guarded --repo .` before committing.
  This checks tracked working files, including shell edits. Check staged differences
  separately if the working files differ from the index. Resolve violations first.
  Use the supplied message or the shared message generation procedure. Omit Claude attribution.
  Preserve Git hooks. Read the commit output and confirm the new hash with `git log -1 --oneline`.
- [ ] Push only on request. Respect `--no-chain`. Use `$pr` only for an authorized pull request.

## Gotchas

- On 2026-12-12 both locations for the old discovery script were empty.
  The project checks above need no helper.
- The trailer helper’s automatic transcript search reads Claude sessions.
  Use `python3 ~/.claude/scripts/verified_trailer.py --filter` without `--transcript auto`
  for a Codex commit in repositories that use the trailer. This records `Verified: none`
  when there is no attributable evidence.
  Report the actual checks separately.
