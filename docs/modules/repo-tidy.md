# Repo tidy and worktree clean-up (`/repo-tidy`)

Answers one question for one repo: what is not merged, not released or left behind?
It lists merged worktrees and branches that can go, and gives a pick for each piece
of unmerged work: merge, delete with a saved copy, or keep. A daily job can remove
finished worktrees by itself.

A **worktree** is a second checkout folder of the same repo. Agent sessions make many of
them, and each can hold gigabytes.

| | |
|---|---|
| **Status** | Optional · stable — has its own tests |
| **Platform** | `/repo-tidy`: any with `git`. The daily job: **macOS only**. |
| **Needs** | `gh` (signed in) to recognise a merged pull request; `lsof`. The daily job needs the [agent janitor](agent-janitor.md) module and the [Orca](https://github.com/stablyai/orca) app: without Orca's list of open tabs, the script counts every worktree as in use and removes nothing. |

## What you get

- `harness/skills/repo-tidy/SKILL.md` — the nine steps, with one approval before anything goes.
- `harness/scripts/worktree_report.py` — the report. With `--apply` it removes merged worktrees and saves what git does not hold.
- `harness/scripts/worktree_archive.py` and `harness/scripts/worktree_facts.py` — the saved copy with its restore proof, and the rules for "merged" and "in use".

## Install

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp -R harness/skills/repo-tidy ~/.claude/skills/
cp harness/scripts/worktree_report.py harness/scripts/worktree_archive.py harness/scripts/worktree_facts.py ~/.claude/scripts/
```

Optional — the daily job, **which deletes finished worktrees by itself** (add `--with-optional`):

```bash optional
mkdir -p ~/.claude/scripts/launchd
cp harness/scripts/launchd/com.gearbox.agent-janitor.worktrees.plist ~/.claude/scripts/launchd/
```

Then type `python3 ~/.claude/scripts/agent_janitor.py install` (from the
[agent janitor](agent-janitor.md) module). It starts each job whose file is in that folder.

## Check it works

```bash
python3 ~/.claude/scripts/worktree_report.py --repo .
```

It prints each worktree with SAFE or KEEP and the reason. It removes nothing without `--apply`.

## Remove

```bash
rm -r ~/.claude/skills/repo-tidy
rm ~/.claude/scripts/worktree_report.py
```

Keep `worktree_archive.py` and `worktree_facts.py`: the plan pipeline uses them. If the
daily job runs, first type `python3 ~/.claude/scripts/agent_janitor.py uninstall`.

## Cautions

- The daily job deletes. It removes a merged worktree after 2 days without a change. It parks
  unmerged work after 14 days: it saves a copy, proves that the copy can be restored,
  then removes the folder and the branch.
- The saved copies are on the same disk. They are not a backup.
