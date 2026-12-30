# Mac care (`/mac-disk-audit`, `/mac-load-audit`, `memory_guard.py`)

Three tools for a Mac that runs many agent sessions. `/mac-disk-audit` finds what fills the
disk and proposes safe groups to delete. `/mac-load-audit` names what uses the
processor and the memory, and tests each cut before it proposes it. `memory_guard.py`
stops the largest command-line job when macOS is about to freeze.

| | |
|---|---|
| **Status** | Optional · stable for the two audits, experimental for the guard |
| **Platform** | **macOS only** |
| **Needs** | `python3`. The guard is scheduled with `fleet schedule` from the [Run Board](run-board.md) module. |

## What you get

- `harness/skills/mac-disk-audit/` — measures, sorts each target by how hard it is to rebuild, deletes only after your yes, and compares the free space before and after.
- `harness/skills/mac-load-audit/` — groups processes by owner (browser, editor, agent sessions, virtual machine, security software) and separates a cause from its result.
- `harness/scripts/memory_guard.py` — optional. It reads the memory pressure and, after several critical readings, stops one process of yours. It never stops an app.

## Install

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp -R harness/skills/mac-disk-audit harness/skills/mac-load-audit ~/.claude/skills/
cp harness/scripts/janitor_paths.py harness/scripts/worktree_archive.py ~/.claude/scripts/
```

Optional — the memory guard (add `--with-optional`):

```bash optional
mkdir -p ~/.claude/scripts
cp harness/scripts/memory_guard.py ~/.claude/scripts/
```

To run the guard all the time, install the [Run Board](run-board.md) module and type
`~/.claude/scripts/fleet/fleet schedule install memory-guard`.

## Check it works

Type `/mac-load-audit`. It measures first and changes nothing.

## Remove

```bash
rm -r ~/.claude/skills/mac-disk-audit ~/.claude/skills/mac-load-audit
rm ~/.claude/scripts/memory_guard.py
```

If you scheduled the guard, first type `~/.claude/scripts/fleet/fleet schedule uninstall memory-guard`.

## Cautions

- `/mac-disk-audit` deletes files after you approve a group. Read the group.
- `memory_guard.py` can stop a job that has unsaved work. It logs each stop. Read
  the list `CANDIDATES` at the top of the file before you schedule it.
