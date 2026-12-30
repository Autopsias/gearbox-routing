---
name: mac-disk-audit
description: Measures what uses disk space on the local Mac, classifies each target by statefulness and rebuild cost, and proposes verified cleanup groups with native tool pruners and before/after APFS Container Free Space checks. Use when the user says "running out of harddisk", "disk is full", "low disk space", "what is taking disk space", "free up disk space", "System Data is huge", "clean caches", or "mac disk audit". macOS only. Not for CPU, memory or swap load (mac-load-audit), one repository's branches and worktrees (repo-tidy), AI harness files (clean-my-ai-harness), or background janitor health (janitor-status).
allowed-tools: [Bash, Read, AskUserQuestion]
effort: medium  # scripts measure; judgment separates rebuildable caches from stateful data and clonefile illusions
---

# /mac-disk-audit — where did Mac disk space go, and what frees it safely?

`scripts/disk_snapshot.py` measures APFS free space and known developer storage roots read-only.
You classify each candidate on two axes (statefulness and rebuild cost), size the cuts honestly,
get an explicit answer naming the groups, and verify physical space gained.

## Hard rules

- Diagnosis is strictly read-only. Use no host `sudo` (`colima ssh -- sudo fstrim -av` runs inside
  the Linux guest VM, never as root on macOS). When a check needs host root, hand the command to
  the user.
- Measure free space with `diskutil info /` (`Container Free Space`, decimal GB + exact bytes)
  before and after every cleanup. Keep one unit across readings (`df -h` prints GiB; `du` and
  tool prune totals overcount APFS `clonefile` blocks).
- NEVER delete, prune, or move pre-existing files without an owner answer to the decision card
  that names the approved groups. A general "proceed" does not authorize deletion.
- NEVER pass `--volumes` to Docker cleanup, NEVER delete VM disk files (`datadisk`, `Docker.raw`),
  and NEVER glob-delete `~/Library/Caches/*`, `/Library/Caches`, `/private/var/folders`,
  `~/Library/Application Support`, `CloudStorage`, `OneDrive*`, `Mobile Documents`, `Mail`,
  `Messages`, `Keychains`, `~/.ssh`, `~/.aws`, or `~/.claude/projects`.
- Prefer each tool's native pruner (`docker builder/image prune`, `uv cache prune`, `pip cache purge`,
  `pnpm store prune`, `npm cache clean --force`, `brew cleanup`, `xcrun simctl delete unavailable`)
  over `rm -rf`, after checking process liveness (`pgrep`) and single lock files (`lsof <dir>/.lock`).
  **ALWAYS check process liveness or single lock files before running `lsof +D <dir>`, and wrap any
  `lsof +D` call in a 10 s timeout** (`lsof +D` walks every open descriptor across all processes and
  wedges for an hour under heavy `xdist` / worker load).
- Delegate git worktree safety to `~/.claude/scripts/worktree_report.py` (`/repo-tidy`). ALWAYS run
  it with `run_in_background`: 86 worktrees took 51 minutes under load, and it prints
  one `[n/total]` line per worktree. NEVER run `git worktree remove --force`.

## Checklist

```
- [ ] 1. Goal: write the target free GB needed now
- [ ] 2. Snapshot: disk_snapshot.py --save (read-only)
- [ ] 3. Drill into unknown roots (--top <dir>) and consult references/targets.md
- [ ] 4. Classify candidates: statefulness x rebuild cost; check locks and open files
- [ ] 5. Decision card (<=3 options): `--real` range, rebuild cost, who acts, undo
- [ ] 6. Execute ONLY the named approved groups via native pruners + per-item re-checks
- [ ] 7. Trim VM sparse disks (colima ssh -- sudo fstrim -av) when Docker was pruned or the report names Colima empty space
- [ ] 8. Snapshot again with --save; report Container Free Space before and after
```

## 1 and 2. Goal and read-only snapshot

State the goal in one line (for example, recover 80+ GB so builds and swap stop failing). Run:

```bash
python3 ~/.claude/skills/mac-disk-audit/scripts/disk_snapshot.py --save
```

ALWAYS run it with `run_in_background` and wait for its completion notice, never a Monitor: it took
over 400 s (load 44) and hit the Bash timeout in the foreground. It prints
APFS `Container Free Space` (`ok`, `WARN` below 50 GB, `HIGH` below 25 GB), container VM disks
and `docker system df`, rebuildable caches (plus live `uv` lock holders), git worktree roots
(including unregistered directories invisible to `git worktree list`), session temp folders
(open or closed owner), and scratch/protected roots. `--save` stores the reading under `~/.machine-governor/disk-audit/` so the post-cleanup run
prints exact deltas. Pass `--include-protected` only when you also need sizes for million-file
protected stores (`~/.gearbox-state`, `~/.claude/projects`, `~/Library/Mail`).

## 3 and 4. Drill down and classify

When large space sits outside the known roots, drill one directory level at a time. The scan skips
cloud and container folders, and `~/Library` under `~`, and it names each folder it did not measure.
NEVER run two scans over the same folder at once, because each one slows the other:

```bash
python3 ~/.claude/skills/mac-disk-audit/scripts/disk_snapshot.py --top ~
```

Read [references/targets.md](references/targets.md) for each candidate's two-axis class
(**disposable cache**, **rebuildable output**, **expensive redownload**, or **stateful / protected**),
native pruner command, marker check, and active-use check (`lsof` on `uv`'s `.lock` or an app's
cache directory; `docker ps` for active containers; `worktree_report.py --repo <dir>` for git
worktrees; bucket checksum check for cloud-backed media).

## 5. Decision card

**ALWAYS name what grew before you offer a cleanup when the report says `It repeats`,** because a
cleanup alone lets the disk fill again (5 low days in December 2026 before the cause was found).
Give the cause and the change that stops it beside the cuts. If less than 5 GB is free, offer the cuts first.

Group safe cuts into at most 3 options (for example: *1. Zero-risk native cache + Docker prune*,
*2. Full routine adding audited worktrees and verified scratch*, *3. Custom named groups*).
Every group states: its gain range, regeneration cost, who acts, and reversibility.
**ALWAYS measure the range of a folder cut first with `disk_snapshot.py --real <dir> [<dir> ...]`
(one run per group), and add up the low ends for the total you promise,** because `du` counts shared
blocks: 30 GB of environments gave back 2.5 GB. It read 168,000 files in 25 s.
**ALWAYS name its `code changes that git has nowhere else` warning in the card, or save those changes first,** because the owner cannot approve a loss that the card leaves out. Note that `/usr/bin/trash` is reversible for ordinary files, **but moving files
to `~/.Trash` on the same APFS volume frees 0 bytes until Trash is emptied**.

## 6 to 8. Apply, trim, and verify

Execute only the groups the owner named, re-checking each item immediately before removal. After
pruning Docker inside Colima, always run `colima ssh -- sudo fstrim -av` (per active profile) so
the host `datadisk` releases free blocks. Finish with `disk_snapshot.py --save` and report the
before and after `Container Free Space` numbers — never claim a tool's self-reported total as
space gained. ALWAYS measure each cache again after its cleanup, because a command can succeed and
free nothing (npm and trivy).

## Gotchas

- **Colima `vz` raw `datadisk` never shrinks on its own.** `docker prune`
  frees blocks inside the guest while `~/.colima/_lima/_disks/colima/datadisk` stays at 75–81 GB
  on macOS until `colima ssh -- sudo fstrim -av` punches holes in the sparse file.
- **`uvx` MCP servers hold `~/.cache/uv/.lock`.** A live `uv` process held `.lock`,
  which makes `uv cache prune` block for 5 minutes (`UV_LOCK_TIMEOUT`) and fail. Also check
  sibling custom caches (`~/.cache/uv-shared` held 22 GB while `~/.cache/uv` held 2 MB).
- **APFS `clonefile` makes `du` overcount shared blocks.** `uv` and `pnpm` clone files (`st_nlink=1`)
  into `.venv` and `node_modules`. Deleting only the cache frees unshared blocks alone; only
  `Container Free Space` measures what the Mac got back.
- **`CacheDelete` shifts free space between readings.** At 8.6 GiB free (`df -h`),
  macOS `deleted` purged ~16 GiB of purgeable space automatically (`26.5 GB` in `diskutil info /`).
  Re-read `Container Free Space` right before and right after your cut, in the same units.
- **Plan session environments filled the disk.** One unmerged plan kept 35 environments
  in `~/.gearbox-state/worktree-venvs`; removing them gave back about 68 GB, and four audits in December did not name them.
  Read the `Plan Session Environments` rows first; see `references/targets.md` before a cut.
- **Unregistered directories inside `.plan-worktrees/`.** `worktree_report.py` walks
  `git worktree list --porcelain`; 3 leftover folders in `example-project/.plan-worktrees` (`5.1 GB`) were
  not registered worktrees and stayed invisible to it. Inspect `disk_snapshot.py`'s unregistered
  list separately before removing.
- **Landed plan worktrees keep their git lock.** Check
  `_plans/<plan>/LAND_NOTICE.txt` via `worktree_report.py`, never PID liveness alone.
- **Transcripts were the largest steady growth.** Sessions add about 2.4 GB a day over two copies
  (`~/.claude/projects`, `~/.gearbox-state/archive`). NEVER delete them: the nightly archive job compresses them in place.
  If `compression.errors` in `~/.gearbox-state/archive/manifest.json` is not 0, repair that job before you look for cuts:
  macOS 27.3 made `ditto` clone files, and the job compressed nothing.
