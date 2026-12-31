# Repo tidy and worktree clean-up (`/repo-tidy`)

Finds the unmerged branches, the unreleased commits and the old worktrees of one repo, and cleans
up after one yes from you. **An optional daily job does this without a question.** It also removes old work
that you did not merge, after it saves a copy.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module repo-tidy
```

| | |
|---|---|
| **Status** | Stable, has its own tests |
| **Platform** | macOS, Linux |
| **Needs** | `gh` (signed in); `lsof`. The daily job also needs the [agent janitor](agent-janitor.md) module. |

A **worktree** is a second checkout folder of the same repo. Agent sessions make many of
them, and each can hold gigabytes.

## Use it

| You say | What happens |
|---|---|
| "is everything merged into main?" | A report and an answer. Nothing is deleted |
| "what is not released yet?" | It counts the commits since the last release |
| "/repo-tidy" or "clean up the worktrees" | It lists what can go, gives a pick for each piece of unmerged work (merge, delete with a saved copy, or keep), and asks one question with at most three answers |

After your yes, it removes exactly that set. It can include remote branches. It then reports
the counts, the free disk space and the file that lets you restore the branches.

It does not merge or release for you. When you pick “merge”, the work goes through a pull request.

## Cautions

- **The [daily job](#the-daily-job) deletes without asking**, also work that you did not merge.
  Read its rules before you start it.
- **The saved copies are on the same disk.** They are not a backup. They are in
  `~/.gearbox-state/worktree-archive/`.
- **With the [Orca](https://github.com/stablyai/orca) app, keep it open.** If Orca is installed
  and gives no list of its open tabs, each worktree counts as in use, and none is removed.

## The daily job

This job is optional. **It deletes by itself.** It looks at the repos in `~/code`, `~/projects` and `~/src`.

- It removes a merged worktree after 2 days without a change, and merged local branches.
- It puts away unmerged or uncommitted work after 14 days without a change. It saves a copy,
  proves that the copy can be restored, then removes the folder and the branch.
- It keeps a worktree that is in use, has an open Orca tab, or belongs to an open plan.
- For work that it cannot put away, it asks you one question with `followup.py`. This needs the
  [follow-up ledger](follow-ups.md) module.

**To get work back:** each saved copy is a folder in `~/.gearbox-state/worktree-archive/`. Its file
`SAVED.txt` names the repo and the branch, and has the commands that restore the work.

## Install

`./install-module repo-tidy` does the whole install.

For the daily job, add `--with-optional`. Then start it with a script of the
[agent janitor](agent-janitor.md) module:

```bash
python3 ~/.claude/scripts/agent_janitor.py install
```

On macOS it becomes a `launchd` job, on Linux a `systemd` timer. **On a Mac, this command also starts
the two clean-up jobs of the agent janitor.** They stop leftover processes and delete old temp files.
[What they delete](agent-janitor.md#what-it-kills-and-deletes)

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp -R harness/skills/repo-tidy ~/.claude/skills/
cp harness/scripts/worktree_report.py harness/scripts/worktree_archive.py harness/scripts/worktree_facts.py \
   harness/scripts/orca_path.py ~/.claude/scripts/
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

## Remove

If the daily job runs, first type `python3 ~/.claude/scripts/agent_janitor.py uninstall`. On a Mac,
this also stops the two clean-up jobs of the agent janitor. Then:

```bash
rm -r ~/.claude/skills/repo-tidy
rm ~/.claude/scripts/worktree_report.py
rm -f ~/.claude/scripts/launchd/com.gearbox.agent-janitor.worktrees.plist
```

Keep `worktree_archive.py`, `worktree_facts.py` and `orca_path.py`: the plan pipeline uses them.

## Files

- `harness/skills/repo-tidy/SKILL.md`: the steps of `/repo-tidy`.
- `harness/scripts/worktree_report.py`: the report, and the removal with `--apply`.
- `harness/scripts/worktree_archive.py` and `harness/scripts/worktree_facts.py`: the saved
  copies, and the rules for "merged" and "in use".
- `harness/scripts/orca_path.py`: finds the command of the Orca app, if you have it.
