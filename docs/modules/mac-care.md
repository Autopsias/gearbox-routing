# Mac care (`/mac-disk-audit`, `/mac-load-audit`, `memory_guard.py`)

Finds what fills your Mac's disk or slows it down, and helps you cut it safely.
The disk audit deletes files only after your yes. The optional memory guard stops processes without asking.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module mac-care
```

| | |
|---|---|
| **Status** | Stable for the two audits, experimental for the guard |
| **Platform** | **macOS only** |
| **Needs** | `python3`. The guard is scheduled with `fleet schedule` from the [Run Board](run-board.md) module. |

## Use it

| You say | What happens |
|---|---|
| `/mac-disk-audit`, or "my disk is full" | Your agent measures the disk, then shows at most 3 cleanup groups with the space each returns and how to undo it. It deletes only the groups you name. |
| `/mac-load-audit`, or "my Mac is slow" | Your agent measures processor and memory use by owner (browser, editor, agent sessions, virtual machine). It names the cause and offers at most 3 tested cuts. It stops nothing without your answer. |

Both audits measure first, and the measurement changes nothing on your Mac. Both use no `sudo` on the Mac.

**The memory guard** watches memory pressure. After two critical readings in a row, it stops the largest of your command-line jobs.
It picks only jobs whose names start with `python`, `node`, `ffmpeg`, `java`, `ruby`, `pytest` or `brain`. It never stops an app.
When free disk space is below 50 GB, it also shows a notification.
To see what it would stop, without stopping anything:

```bash
python3 ~/.claude/scripts/memory_guard.py --check
```

## Cautions

- **The guard can destroy unsaved work.** It ends the job, and forces it after 5 seconds. It logs each stop to `~/.machine-governor/memory-guard.log`. Read the list `CANDIDATES` at the top of the file before you schedule it.
- **`/mac-disk-audit` deletes files after you approve a group.** Read the group. Files moved to the Trash free no space until you empty it.

## Install

`./install-module mac-care` does the whole install. Add `--with-optional` for the memory guard.
To run the guard all the time, install the [Run Board](run-board.md) module and type `~/.claude/scripts/fleet/fleet schedule install memory-guard`.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp -R harness/skills/mac-disk-audit harness/skills/mac-load-audit ~/.claude/skills/
cp harness/scripts/janitor_paths.py harness/scripts/worktree_archive.py ~/.claude/scripts/
```

Optional, the memory guard:

```bash optional
mkdir -p ~/.claude/scripts
cp harness/scripts/memory_guard.py ~/.claude/scripts/
```

</details>

## Check it works

Type `/mac-load-audit`. It measures first and changes nothing.

## Remove

```bash
rm -r ~/.claude/skills/mac-disk-audit ~/.claude/skills/mac-load-audit
rm ~/.claude/scripts/memory_guard.py
```

If you scheduled the guard, first type `~/.claude/scripts/fleet/fleet schedule uninstall memory-guard`.

## Files

- `harness/skills/mac-disk-audit/`: the disk audit.
- `harness/skills/mac-load-audit/`: the load audit.
- `harness/scripts/memory_guard.py` (optional): the guard.
