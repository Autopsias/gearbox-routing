# Repo tidy and worktree clean-up (`/repo-tidy`)

Shows what in one repo is not merged, not released or left behind, and cleans it up after
one yes from you that names what goes. An optional daily job, on macOS only, deletes
finished and old worktrees by itself, without a question.

```bash
./install-module repo-tidy
```

| | |
|---|---|
| **Status** | Optional · stable, has its own tests |
| **Platform** | `/repo-tidy`: macOS or Linux with `git`. The daily job: **macOS only**. |
| **Needs** | `gh` (signed in); `lsof`; the [Orca](https://github.com/stablyai/orca) app to remove worktrees. The daily job also needs the [agent janitor](agent-janitor.md) module. |

A **worktree** is a second checkout folder of the same repo. Agent sessions make many of
them, and each can hold gigabytes.

## Use it

| You say | What happens |
|---|---|
| "is everything merged into main?" | A report and an answer. Nothing is deleted |
| "what is not released yet?" | It counts the commits since the last release |
| "/repo-tidy" or "clean up the worktrees" | It lists what can go, gives a pick for each piece of unmerged work (merge, delete with a saved copy, or keep), and shows one card with at most three options |

After your yes, it removes exactly that set. It can include remote branches. It then reports
the counts, the free disk space and the file that lets you restore the branches.

It does not merge or release for you.

## What you get

- `harness/skills/repo-tidy/SKILL.md`: the steps of `/repo-tidy`.
- `harness/scripts/worktree_report.py`: the report, and the removal with `--apply`.
- `harness/scripts/worktree_archive.py` and `harness/scripts/worktree_facts.py`: the saved
  copies, and the rules for "merged" and "in use".

## Install

`./install-module repo-tidy` does these steps for you.

For the daily job, **which deletes by itself**, add `--with-optional`. Then type
`python3 ~/.claude/scripts/agent_janitor.py install` (from the
[agent janitor](agent-janitor.md) module). It starts each job whose file is in the
`launchd` folder.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp -R harness/skills/repo-tidy ~/.claude/skills/
cp harness/scripts/worktree_report.py harness/scripts/worktree_archive.py harness/scripts/worktree_facts.py ~/.claude/scripts/
```

The optional daily job:

```bash optional
mkdir -p ~/.claude/scripts/launchd
cp harness/scripts/launchd/com.gearbox.agent-janitor.worktrees.plist ~/.claude/scripts/launchd/
```

</details>

## Check it works

```bash
python3 ~/.claude/scripts/worktree_report.py --repo .
```

It prints each worktree with `SAFE` or `KEEP` and the reason. It removes nothing without
`--apply`.

## The daily job

The job looks at the repos in `~/code`, `~/projects` and `~/src`.

- It removes a merged worktree after 2 days without a change, and merged local branches.
- It **parks** unmerged or uncommitted work after 14 days without a change. It saves a copy,
  proves that the copy can be restored, then removes the folder and the branch.
- It keeps a worktree that is in use, has an open Orca tab, or belongs to an open plan.
- For work that it cannot park, it books one question with `followup.py`. This needs the
  [follow-ups](follow-ups.md) module.

## Remove

If the daily job runs, first type `python3 ~/.claude/scripts/agent_janitor.py uninstall`.
Then:

```bash
rm -r ~/.claude/skills/repo-tidy
rm ~/.claude/scripts/worktree_report.py
rm -f ~/.claude/scripts/launchd/com.gearbox.agent-janitor.worktrees.plist
```

Keep `worktree_archive.py` and `worktree_facts.py`: the plan pipeline uses them.

## Cautions

- **The daily job deletes without asking.** It can remove work that you did not merge, after
  it saves a copy.
- **The saved copies are on the same disk.** They are not a backup. They are in
  `~/.gearbox-state/worktree-archive/`.
- **Without the Orca app, no worktree is removed.** If Orca gives no list of its open tabs,
  every worktree counts as in use. The report still works.
