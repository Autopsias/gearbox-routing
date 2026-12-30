---
name: plans-tidy
description: Puts all open plans of all your repositories in one numbered order with one page, and keeps it true. On the first run it finds the plans that exist. Later it finds where the owner's plan order, the plan folders and the Orca session tabs disagree, and proposes the fix - a number for a new plan, the tab of a moved session, a number for a session with no plan, a done mark for a finished tab. Works without Orca too (order, numbers and page). Use when the owner says "plans tidy", "which plans are open in all my repos", "tidy the Orca tabs", "rescan the plans and sessions", "relabel the tabs", "which plans have no session", "a new plan has no number", or "some sessions have no number". Not for running a plan (plan-execute) and not for git branches or worktrees (repo-tidy).
allowed-tools: [Bash, Read, Edit]
---

# Plans tidy

The order file `~/.gearbox-state/dispatch/open-plans-order.json` is the owner's order of the open
plans. The page job `scripts/open_plans_page.py` of this skill reads it. The job writes the
Open Plans page (`~/.gearbox-state/dispatch/open-plans.html`, or the file of `--page`) and names each
session tab and each plan page in Orca (`1a · #2 label`). This skill repairs the order file
after plans and sessions changed. The job then does all the labels. Read the `_readme` field
of the order file for the meaning of each field, and `positions` in the job for the number rule.

A plan here is a folder `_plans/<name>/` with a `manifest.json`, as /plan-builder writes it.

A number means: the same number with different letters can run at the same time. A
plan gets a higher number when it waits for another plan (`after`) or declares a same
file as another plan of its repository. The job computes both. Never set a number by hand.

Every session tab gets a number, also a session with no plan (owner rule). Such
a session declares no files, so the agent judges it from its transcript and records the
judgement in the `sessions` list of the order file. Only an empty shell with no agent has
no number.

## First run: no order file yet

1. Ask the owner which folders hold their repositories. Never guess a home folder.
2. Show the proposed order. This command writes nothing:

   ```bash
   python3 ~/.claude/skills/plans-tidy/scripts/plans_scan.py --init ~/code
   ```

   Each open plan gets a number, oldest first. A merged plan goes to `done`. A plan with no
   change for 14 days is only listed in `quiet_plans_left_out`.
3. Ask the owner for their yes, or for a different order. Then run the same command with `--write`.
   It never writes over an order file that exists.
4. Continue with step 5 of the checklist.

To write the page every 5 minutes, the owner adds one line with `crontab -e`. Put the path that
`command -v python3` prints at the place of `<python3>`: a scheduled job does not know your PATH and can start an old Python.
`*/5 * * * * <python3> ~/.claude/skills/plans-tidy/scripts/open_plans_page.py`

**Without Orca** the scan says `"orca": false`. Then use only the rows of the table in step 2 that
speak of a plan (`landed`, `unlisted_active`). There is no tab to name, so skip the rest.

## Checklist

- [ ] 1. Run the scan
- [ ] 2. Sort each finding into an action
- [ ] 3. Show one proposal and get the owner's yes
- [ ] 4. Back up and edit the order file
- [ ] 5. Run the page job and read the names back from Orca
- [ ] 6. Report

## 1. Run the scan

```bash
python3 ~/.claude/skills/plans-tidy/scripts/plans_scan.py        # optional argument: days of quiet that still count as active, default 14
```

The scan changes nothing. It takes about 20 seconds, and some minutes when Orca is slow.

## 2. Sort each finding into an action

| Finding in the scan | Action to propose |
|---|---|
| `listed` plan with `landed: true` | Move the plan from `waves` to `done` (noting the commit SHA from `land_notice`) |
| `listed` plan with `tab: closed` | `session_guess` names one tab: set `term` to it. No guess: remove `term` and `session`. When `landed: false` and `tab` is `closed` or `none`, also check `git log origin/<default> --grep=<slug>` before keeping it in `waves` (catches PR-merged plans that lack `LAND_NOTICE.txt` or parked `pr-merged-unexpected`) |
| `listed` plan with `tab: none` and a `session_guess` with tabs | Add `term`, `label` and `session` |
| `unlisted_active` plan that runs, or has a page or a session | Add it to a wave with the next free number `n`, a short `label`, and `after` when its PLAN says it waits for a plan |
| `unlisted_active` plan that only waits for a merge or for the owner | List it for the owner; add it only on the owner's word |
| `idle_tabs_without_done_mark` | Read the last lines of the tab. Rename it to `done · <its title>` only when the session says its work is finished and asks the owner nothing |
| Plan with no tab at all | List it under "active, no tab in Orca" |
| `sessions_without_number` | Judge the session (see below) and add it to `sessions`: `term`, `label`, `session`, `after`, `clash`, `why` |
| `sessions_closed` | Remove the entry from `sessions` |
| `duplicate_plan_tabs` | Each plan should have at most one `PLAN.html` tab across all worktrees. Keep the tab in the plan's session worktree (or plan-dir repo when it has no session) and propose `orca tab close --page <browserPageId>` on extras |
| `wrong_plan_urls` | Propose closing the stale/wrong-copy tab (e.g. `~/.claude/_plans/...`) and opening `file://<dir>/PLAN.html` in the right worktree via `orca tab create --worktree path:<wt> --url file://<dir>/PLAN.html` |
| `repo_mismatches` | Flag every session or `PLAN.html` tab sitting in the wrong git repository; propose closing/moving a misplaced `PLAN.html` tab, and warn the owner on a misplaced running session (what to move and by when) |
| `done_plan_tabs` | Check whether any post-release watch or verification criterion is still open; propose `orca tab close --page <browserPageId>` only if fully finished |

When `session_guess` names two or more tabs, read the screen of each
(`orca terminal read --terminal <handle> --screen`, or `--limit <n>` to page earlier output;
there is no `--lines` flag) and pick the tab that names the plan. When no tab is clear, say so
and leave `term` out; a wrong tab name is worse than no name.

### Judge a session with no plan

Read its transcript (`~/.claude/projects/<cwd with - for each other character>/*.jsonl`, or the same path below
`~/Library/Application Support/orca/claude-profiles/*/home/`, the file whose title record equals the tab title) or, when no transcript is readable, its
screen (`orca terminal read --terminal <handle> --screen`). Answer three questions and write the answers in `why`:

1. **What does it wait for?** A plan number it names (a hold, a merge it needs) goes in `after`.
2. **Which files does it change, in which repository?** Compare them with the `touches` of
   each plan of that repository. A plan that declares a same file goes in `clash`.
3. **Does it change nothing** (a watcher, a scan that writes only reports)? Then both lists stay empty.

A session that waits for nothing and shares no file gets number 1 and runs beside all others.

## 3. Show one proposal and get the owner's yes

The order file is the owner's order. Show every proposed change in one table (plan, field,
old value, new value) and wait for the owner's yes before any write. A new plan's wave and
`after` are the owner's call when the PLAN does not state them.

## 4. Back up and edit the order file

Copy the order file to `open-plans-order.json.bak-<date>` first. Edit only the fields from
the proposal.

## 5. Run the page job and read the names back

```bash
python3 ~/.claude/skills/plans-tidy/scripts/open_plans_page.py     # the last words say "tabs renamed N", or "no Orca"
```

When a scheduled job writes the page to another file, add the same `--page`. Run the job again after one minute. The work is done when it prints `tabs renamed 0`
and the scan shows `tab: open` with the new title for each changed plan.

## 6. Report

Give the table of numbers (which plans and sessions share a number), the judgement for each
session with no plan, the active plans with no tab, and each plan you did not match to a tab.

## Hard limits

- Never close a session tab. A `done ·` mark is the most this skill does to a finished tab. Closing duplicate, stale, or finished `PLAN.html` browser tabs is allowed only after the owner approves the proposal.
- Never move a tab by a drag. Orca has no command for it, and a drag takes the owner's screen.

## Gotchas (each one happened)

- 2026-12-04: the title of a tab is in `visualLayouts` of `orca terminal list
  --include-visual-layouts`. The `title` field of a terminal record is Orca's automatic
  title and stays the old one after a rename.
- 2026-12-04: Orca answers late under load (74 s for one call). A read right after a
  rename shows the old name, and the job then reports the same renames two times.
- 2026-12-04: pass a tab title as one argument (`--title "1a · #2 x"`). An unquoted title
  makes Orca read `·` as a command.
- 2026-12-04: a name typed by hand on a plan tab lasts at most 5 minutes. Change `label`
  in the order file.
- 2026-12-04: `orca agent read` cannot read a session of agent type `antigravity`. Read
  its screen with `orca terminal read --terminal <handle> --screen`.
- 2026-12-07: reloading a `PLAN.html` tab wipes a transient `document.title` set by
  `orca eval`. Keep `open_plans_page.py` writing `sessionStorage`/`localStorage` and
  `PLAN.html` restoring it in `<head>` so reloads keep the label with zero delay.
- 2026-12-07: `orca tab list --worktree all --json` stores the tab's worktree inside
  `worktreeId` (`<repo-id>::<path>`), not a top-level `worktreePath` field.
- 2026-12-14: Orca structured Antigravity panes appear in `orca worktree ps` with
  `address: "orca_session_id:..."` and have no PTY `term_` handle, so
  `open_plans_page.py` cannot rename them via `orca terminal rename`. Leave `term`
  out for those plans and record `orca_session_id:...` in `note`.
