---
name: repo-tidy
description: Brings one git repository to a clean state and answers what is not merged, not released or left behind. Lists merged worktrees and branches that can go, gives one line with a pick for each piece of unmerged work (merge, delete with a saved copy, or keep), finds finished plans that are still open, and counts commits since the last release. Deletes only after one owner yes that names the set. Use when the owner says "/repo-tidy", "is everything merged into main", "what is not merged yet", "what should we do with these branches", "clean up the worktrees", "prune old branches", "what is not released yet", or "what can we close and clean in this repo". Not for making a commit or PR (pr), cutting the release (the repo's own release skill), dead code (declutter), Orca tab names (plans-tidy), harness config (clean-my-ai-harness), or whole-Mac disk space (mac-disk-audit).
allowed-tools: [Bash, Read, AskUserQuestion]
---

# Repo Tidy

One repo per run. The checks live in one script,
`~/.claude/scripts/worktree_report.py` — the same one the daily janitor job runs — so
this skill and the daily job never disagree about what "safe" means. Read its docstring
for the exact rules; do not restate them here.

The daily job already removes merged work that nobody changed for 2 days (owner decision,
2026-12-26). It also parks work that stayed unmerged for 14 days: it saves a copy, proves that
the copy can be restored, then removes the folder and the branch (owner decision).
One owner question (`/followups`, key `old-unmerged-work`) lists what it could not park. Use this
skill for the rest: unmerged work, remote branches,
plans that ended but are still open, a repo that must be clean now, and the answer to that question.

A question alone ("is everything merged?") needs steps 1–6 and an answer. It is not a yes to delete.

## Checklist

```
- [ ] 1. Name the live sessions in this repo
- [ ] 2. Fetch with prune
- [ ] 3. Run the report for this repo
- [ ] 4. Run the plan sweep dry run (only if _plans/ exists)
- [ ] 5. Classify the remote branches
- [ ] 6. Read each piece of unmerged work and pick: merge, delete or keep
- [ ] 7. Show one decision card, wait for the yes
- [ ] 8. Apply exactly the approved set
- [ ] 9. Report what changed and how to restore it
```

**1. Live sessions.** List every `claude` and `codex` process whose cwd is inside the repo
(`lsof -a -d cwd -Fpcn`; without `-a` the filters OR together and list every process on the
Mac), and the transcripts written in the last hour. Ask the owner how many
sessions should be active if the count is unclear. A worktree a live session uses is never
in the card, whatever the script says. Say that someone works in a folder only from what you
measured now: a process, a file changed today, or `orca terminal list`. A memory note or a plan
record is not proof.

**2. Fetch.** `git -C <repo> fetch --prune origin`. Without `--prune`, branches GitHub
already deleted still show as remote branches and every count is wrong. A repo with no
`origin` remote (`git remote`) skips this step and step 5: the report then compares
worktrees with the local `main` or `master`.

**3. Report.** `python3 ~/.claude/scripts/worktree_report.py --repo <repo>`. It deletes
nothing. It prints every worktree as SAFE or KEEP with each failing reason, the merged local
branches, and then what no rule can settle: `UNMERGED WORK`, `OPEN PLANS WITH MERGED WORK`, and
`NOT RELEASED OR NOT PUSHED`. A squash merge counts as merged. A scan of many large worktrees can
pass two minutes: run it with `run_in_background`.

**4. Plan sweep** (repos with `_plans/` only).
`python3 ~/.claude/skills/plan-execute/scripts/run.py plans-sweep` from the repo root.
Note its LEFTOVER rows. `--apply` also removes stale plan locks it lists. For each plan in the
report's `OPEN PLANS WITH MERGED WORK`, read its `LAND_NOTICE.txt` and the state of its sessions.
It goes in the card as "close it" only when every session is done and no process runs it.
Read its acceptance report too: a check that waits for real use (`NEVER CHECKED`, "after landing")
must be in `/followups` before the plan closes (2026-12-26: a seven-night check was in no list).

**5. Remote branches.** Read every PR in one call:
`gh pr list --state all --limit 2000 --json headRefName,state,number,headRefOid` (one call,
not one per branch). A branch is a candidate only when its newest PR is MERGED and its tip
(`git for-each-ref '--format=%(objectname) %(refname:short)' refs/remotes/origin`) equals
that PR's `headRefOid`; a tip that moved after the merge holds unmerged work. A branch whose
PR was CLOSED without a merge goes in the card as its own option, never in the merged set.
A branch with an open PR, or with no PR, stays (names like `preserve/` and `keep/` are
deliberate).

**6. Unmerged work.** For each row, read the commits (`git log <default>..<branch>`) and the
diff (`git diff <default>...<branch>`), then write one line for the owner: what it holds in plain
words, your pick, and the reason.
A row `merged, but not committed: <files>` has no commit to read: compare each file with the default
branch (`git -C <folder> diff <default> -- <file>`). Never call a repo "all merged" while such a row
stands (2026-12-26: two edits with owner decisions stood in a merged folder).
- **Merge** when it is finished and still wanted. It goes through the repo's own route (a PR, or
  the by-hand merge in its AGENTS.md), never through this skill.
- **Delete with a saved copy** when the default branch has it in another form, a tag holds it, or
  it is out of date. `0 of them new` points to this, but it counts lines only: confirm in the
  diff. When a good idea dies with the branch, book it (`/followups`).
- **Keep** when its plan is open, a session uses it, or you cannot tell. Say what would settle it.

**7. Decision card.** At most three options, each with counts, GB and what is kept, for
example: (1) your pick for every row, (2) only what is merged, (3) nothing. With unmerged work,
put the lines from step 6 in one table above the options.
Name every KEEP row that the owner might expect to go, with its reason.
Deleting needs the owner's yes to this card; a yes to an earlier question does not carry over.
Take every count and GB figure in the card from the step 3–5 output; never add up a list by
hand (2026-11-15: three hand counts were wrong — 38 for 37 worktrees, 14 for 3 remote
branches, 8 for 7 lock files, the eighth an active plan's).
State unreleased commits as a fact with the name of the repo's release skill. A release is its own
request: never cut one here, and never put it in this card.

**8. Apply.**
- Worktrees and merged local branches: `worktree_report.py --repo <repo> --apply`. It
  re-checks each SAFE row, writes the recovery file before the first removal, and prints
  `kept <path>: <reason>` for any row that changed since step 3. Ignored files of merged work
  (session memory, plan records) are first copied to `~/.gearbox-state/worktree-archive/`; the
  `removed` line names the folder, and its `SAVED.txt` has the restore commands.
- Old unmerged work that the owner wants out of the way: `worktree_report.py --repo <repo>
  --park [<path or branch> ...]`. It saves the commits (`branch.bundle`), the uncommitted
  edits and the untracked files in the same archive, restores the copy once and compares it,
  then removes the worktree and the branch. No name parks the whole list at the end of the daily report. An open plan stays.
  It refuses work under 14 days old. A younger branch goes only when a tag or a remote branch
  holds its last commit: write `<sha> <branch>` to the recovery file, then `git branch -D`.
  Otherwise its pick is "keep" until it is 14 days old.
- Plan leftovers: `run.py plans-sweep --apply`. An ended plan that is still open: first copy its
  `_plans/<plan>` to the main checkout when only a side checkout has it, then
  `run.py retire-plan <plan dir> --reason "<why it ended>"`.
- Remote branches: first append `<sha> <branch>` for each to the recovery file, then
  `git push origin --delete <branch> ...`, then `git fetch --prune`.

**9. Report.** Counts removed and kept, the recovery file path, free disk before and after
(`diskutil info / | grep "Container Free Space"` in decimal GB; `df -h` optional beside it), and anything left for the owner. Then fast-forward the primary checkout if
nothing blocks it.

## Gotchas (each one happened)

- `git cherry` is not proof that work is merged. It said yes to work inside a merge commit, to an
  indentation fix, and to work that was reverted later. Use the report's facts and the diff.
- A memory note of 12 days before said that an agent worked in a folder. The session repeated it
  as a fact in several replies, but the plan had ended the day after the note. Measure in step 1.
- A plan worktree can sit exactly on `origin/main` while its plan is still running. The
  script keeps it only through its plan lock (`LAND_NOTICE.txt` must say LANDED). Never
  remove a plan lock because its pid is dead: an active plan showed `alive=False`.
- `git push origin --delete a b c` fails for every branch when one of them is already gone
  on GitHub. Fetch with `--prune` first (step 2), and on a failure re-run with only the
  branches `git ls-remote --heads origin` still lists.
- The script counts a squash merge as merged in two cases: a merged pull request has the tip in
  its history, or a merge into the default branch would change nothing. After a squash by hand,
  later work on the same lines makes that merge conflict, and the worktree stays. Leave it, or
  use `--park`.
- `plans-sweep --apply` can keep worktrees its dry run called LEFTOVER. Its output prints
  the reason on a `kept` line; remove those with step 8 only if the report calls them SAFE.
- A plan merged by hand keeps its lock until someone closes it. Run
  `run.py retire-plan <plan dir> --reason "merged by hand"`: it saves the ignored files and
  removes the worktree and the local branch. Never write LANDED into a notice yourself.
- A merged worktree still stays when it holds a file that can be a secret (`.env`, a key),
  more than 2 GB of ignored files, another worktree inside it, submodules, or an edit that Git
  was told to hide (`skip-worktree`). Name such rows in the card.
