---
name: review
description: Routes explicit $review requests to a fast diff review or an adversarial review. Use --fast for changes and --deep for a plan or design.
---

# Review a change

Use only for an explicit review request. Keep the requested scope and base.
Follow `AGENTS.md` and project `.codex/` instructions before legacy guidance.

- For repository-wide health, direct the user to `$repo-health`.
- For `--deep`, plans or architecture, use `$adversarial-review` with the requested scope.
  Name the reviewers that actually participated. A handoff does not count as a second review.
- For `--fast` or a diff without a mode, use the installed Codex CLI.
  Choose one command from this table.

| Scope | Command |
|---|---|
| Staged, unstaged and untracked changes | `codex review --uncommitted` |
| Branch or pull request | `codex review --base <base-ref>` in the checkout for the requested head |
| Single commit | `codex review --commit <sha>` |

Confirm the requested head and base before a branch review. Fetch the base first.
If the CLI cannot run or the requested scope is narrower, review the requested diff here.
Report which path ran and any missing evidence. A failed command is not a clean review.

## Gotcha

On 2026-12-12 the fast reviewer skill was absent from the catalog. Use the CLI directly.
