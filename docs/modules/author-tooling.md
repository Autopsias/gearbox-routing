# The original author's own tooling (not for general use)

**You do not need these files. Do not install them.** They deploy and check the author's private setup.

`harness/` is a copy of one working setup, so these tools came with it.
They expect a private Git repo, a fixed folder layout and files that this repo does not include.
No module uses this page, and it has no install command.

| Files | What they do for the author |
|---|---|
| `harness/scripts/gearbox`, `gearbox-codex.py`, `gearbox-classify.py`, `deploy.pathspec` | Copy a private source repo to `~/.claude` and the Codex skill folders, and bring local edits back. `deploy` and `harvest` commit and push. |
| `harness/scripts/gearbox-weekly-drift.sh`, `doc_check.py` | A weekly check for differences and for wrong claims in docs, with a macOS notification. |
| `harness/scripts/quiesce-check.sh` | Checks that no session writes to `~/.claude` before a deploy. |
| `harness/scripts/verify-assignments.sh`, `harness/epic-dev-assignments.yaml` | Check the model and effort of each `/epic-dev` subagent against one table. |
| `harness/scripts/install-hooks.sh`, `harness/githooks/` | Connect Git hooks to the private repo. Here the script looks for a top-level `githooks/` folder and stops with an error. |
| `harness/skills/*/codex/` and `*/manifest.toml` | Codex versions of some skills, which `gearbox deploy` copies to `~/.codex/skills/`. |

If you want one Codex skill, copy its `SKILL.md` by hand.
`gearbox-codex.py render` can also copy them and takes `--claude-dir`, `--pathspec` and `--codex-skills`.
It is written for the author's layout, so use it at your own risk.

If you only want a secret scan before each commit, run `gitleaks protect --staged` in a `pre-commit` hook.
