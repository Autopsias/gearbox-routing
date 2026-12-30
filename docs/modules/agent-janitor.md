# Agent janitor (macOS)

Cleans up after Claude Code and Codex sessions. Every 30 minutes it kills
helper processes that a dead session left behind. Once a day it deletes old
temp folders and old Codex session logs.

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | **macOS only** (uses `launchd`, and the macOS forms of `ps` and `lsof`) |
| **Needs** | `/usr/bin/python3`. Codex is optional. |

## What you get

- `harness/scripts/agent_janitor.py` — the tool. Subcommands: `reap`, `prune`, `status`, `install`, `uninstall`.
- `harness/scripts/janitor_paths.py` (path safety checks), `harness/scripts/janitor_codex_broker.py` — helpers that the tool imports. Copy both, or the tool fails to start. The second one recognises a Codex broker process. A broker counts as one process: its tree is its MCP servers (up to 134 were seen), and a broker whose working folder is gone counts as dead.
- `harness/scripts/janitor_lima.py` — finds Linux virtual machine helpers (`limactl hostagent`) whose machine is gone, and old Docker build cache. Required.
- `harness/scripts/worktree_archive.py` — the shared check for git work that is saved nowhere else. Required.
- `harness/scripts/launchd/` — the two `launchd` job templates. `install` fills in your home path and loads them.
- `harness/hooks/agent-janitor-sessionend.py` — optional `SessionEnd` hook that cleans up the ending session at once.
- `harness/skills/janitor-status/` — `/janitor-status`: a health report.
- `harness/skills/janitor-stop/` — `/janitor-stop`: stops both jobs at once.

## Install

Look at what it would do before you load the jobs:

```bash
mkdir -p ~/.claude/scripts ~/.claude/hooks ~/.claude/skills
cp harness/scripts/agent_janitor.py harness/scripts/janitor_paths.py harness/scripts/janitor_codex_broker.py \
   harness/scripts/janitor_lima.py harness/scripts/worktree_archive.py ~/.claude/scripts/
mkdir -p ~/.claude/scripts/launchd
cp harness/scripts/launchd/com.gearbox.agent-janitor.{reap,prune}.plist ~/.claude/scripts/launchd/
cp harness/hooks/agent-janitor-sessionend.py ~/.claude/hooks/
cp -R harness/skills/janitor-status harness/skills/janitor-stop ~/.claude/skills/
python3 ~/.claude/scripts/agent_janitor.py reap --dry-run
python3 ~/.claude/scripts/agent_janitor.py prune --dry-run
python3 ~/.claude/scripts/agent_janitor.py install
```

Optional — the session-end hook (add `--with-optional`). `./install-module agent-janitor` adds this to `~/.claude/settings.json` for you. By hand: add each entry to the matching list under `"hooks"`, and keep your own entries.

```json optional
{
  "hooks": {
    "SessionEnd": [
      {"hooks": [{"type": "command", "command": "~/.claude/hooks/agent-janitor-sessionend.py", "timeout": 30, "async": true}]}
    ]
  }
}
```

## Check it works

Run `/janitor-status` in Claude Code, or:

```bash
python3 ~/.claude/scripts/agent_janitor.py status
```

Look for a recent `heartbeat:` line. `install` also prints that it skipped the
`worktrees` job. That job deletes finished worktrees, so it is a separate choice in the
[repo tidy](repo-tidy.md) module.

## Remove

Run `/janitor-stop`, or `python3 ~/.claude/scripts/agent_janitor.py uninstall`. Then:

```bash
rm ~/.claude/scripts/agent_janitor.py ~/.claude/scripts/janitor_{paths,codex_broker,lima}.py
rm ~/.claude/scripts/worktree_archive.py ~/.claude/hooks/agent-janitor-sessionend.py
rm -r ~/.claude/scripts/launchd ~/.claude/skills/janitor-status ~/.claude/skills/janitor-stop
```

Run `./install-module --remove agent-janitor` to take the `SessionEnd` entry out of `settings.json`.

## Cautions

- **After `install`, it kills processes and deletes files without asking.**
  - It kills only processes that belong to a session that is dead for more
    than 10 minutes. If a run would kill more than 20, it refuses the whole run
    (exit 3) and kills nothing. Other matches are reported, not killed.
  - Once a day it deletes: session scratch folders older than 2 days under
    `/private/tmp/claude-<uid>/` (14 days when they hold git work that is saved
    nowhere else), pytest folders and old test homes in `$TMPDIR` older than 1
    day, plugin temp folders and `/private/tmp/claude-*-cwd` marker files older
    than 7 days, Codex session logs older than 60 days, Docker build cache not
    used for 7 days, and Python bytecode of folders that no longer exist. If a
    run would delete more than 20 GB or 500 paths, it refuses the whole run and
    deletes nothing. Scratch folders have their own limit: 400 folders or 15 GB
    in one run.
  - **Copy a file you want to keep out of a scratch folder within 2 days.** The
    limit was 14 days before this version.
  - A protect list stops it from deleting your projects, settings, skills,
    hooks, history and credentials. It refuses to delete in a scratch folder
    that another user owns or can write.
- Logs: `~/.claude/logs/agent-janitor.log`.
- The `/janitor-status` text mentions `gearbox deploy`, a tool of the original
  author. Ignore those lines.
