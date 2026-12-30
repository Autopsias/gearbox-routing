# Agent janitor (macOS)

Cleans up processes and temp files that dead Claude Code and Codex sessions leave behind.
After you run `install`, it kills processes and deletes files **without asking you**.
It looks for processes every 30 minutes and deletes old files once a day.

```bash
./install-module agent-janitor
```

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | **macOS only** (uses `launchd`, and the macOS forms of `ps` and `lsof`) |
| **Needs** | `/usr/bin/python3`. Codex is optional. |

## Look first, change nothing

After the files are copied and before you run `install`, run the two dry runs:

```bash
python3 ~/.claude/scripts/agent_janitor.py reap --dry-run
python3 ~/.claude/scripts/agent_janitor.py prune --dry-run
```

They kill and delete nothing. They only add lines to the janitor's log.

- `reap` lists processes. Only the group marked `KILLABLE` would be killed.
- `prune` prints `deleted:` with a count and size. In a dry run, this is what it **would** delete. It lists the first 20 paths.
- The `prune` dry run does not show the Docker build cache, the Python bytecode or the plan environments that a real run also deletes.

## Use it

After you read the lists, start the two scheduled jobs:

```bash
python3 ~/.claude/scripts/agent_janitor.py install
```

| You type | What happens |
|---|---|
| `/janitor-status` | A health report: are the jobs running, what they killed or deleted lately, what to fix |
| `/janitor-stop` | Stops both jobs at once, without asking, and checks that they are gone |

## What it kills and deletes

**Processes.** It kills a leftover agent process when its parent is gone and the temp folder of its session has had no change for 2 hours.
The process must also be at least 10 minutes old.
It also kills a Codex helper whose working folder is gone, and a Linux virtual machine helper (`limactl`) whose machine is gone.
Other matches are only reported.

**Files**, once a day:

| What | Deleted when older than |
|---|---|
| Session temp folders under `/private/tmp/claude-<uid>/` | 2 days (14 days with git work saved nowhere else) |
| pytest folders and old test folders in `$TMPDIR` | 1 day |
| Plugin temp folders and `/private/tmp/claude-*-cwd` files | 7 days |
| Docker build cache | 7 days without use |
| Codex session logs | 60 days |
| Python bytecode in `/private/tmp/pycache` | When its source folder is gone |

It also removes the Python environments of merged plans, when the `/plan-execute` skill is installed.

## Limits

- A run that would kill more than 20 processes kills nothing.
- A run that would delete more than 20 GB or 500 paths refuses those deletes. pytest and test folders have their own limit per run.
- Session temp folders stop at 400 folders or 15 GB in one run. The rest waits.
- A protect list under `~/.claude` keeps your projects, settings, skills, hooks, history and credentials.
- It does not delete in a session temp folder that another user owns or can write.

## What you get

| File in `harness/` | What it does |
|---|---|
| `scripts/agent_janitor.py` | The tool. Subcommands: `reap`, `prune`, `status`, `install`, `uninstall`. |
| `scripts/janitor_paths.py`, `scripts/janitor_codex_broker.py`, `scripts/janitor_lima.py`, `scripts/worktree_archive.py` | Parts that the tool needs. Copy all of them. |
| `scripts/launchd/` | The job templates. `install` loads them. |
| `hooks/agent-janitor-sessionend.py` | Optional hook that cleans up a session's processes when it ends. |
| `skills/janitor-status/`, `skills/janitor-stop/` | The two commands. |

## Install

`./install-module agent-janitor` does the copy steps for you. It prints the dry runs and `install` for you to run yourself.
Add `--with-optional` for the session-end hook.

<details>
<summary>Install by hand</summary>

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

Optional, the session-end hook. Add the entry to the matching list under `"hooks"` in `~/.claude/settings.json`, and keep your own entries.

```json optional
{
  "hooks": {
    "SessionEnd": [
      {"hooks": [{"type": "command", "command": "~/.claude/hooks/agent-janitor-sessionend.py", "timeout": 30, "async": true}]}
    ]
  }
}
```

</details>

## Check it works

Run `/janitor-status` in Claude Code, or:

```bash
python3 ~/.claude/scripts/agent_janitor.py status
```

Look for a recent `heartbeat:` line. `install` also prints that it skipped the `worktrees` job.
That job removes finished worktrees, so it is a separate choice in the [repo tidy](repo-tidy.md) module.

## Remove

Run `/janitor-stop`, or `python3 ~/.claude/scripts/agent_janitor.py uninstall`. Then:

```bash
rm ~/.claude/scripts/agent_janitor.py ~/.claude/scripts/janitor_{paths,codex_broker,lima}.py
rm ~/.claude/scripts/worktree_archive.py ~/.claude/hooks/agent-janitor-sessionend.py
rm -r ~/.claude/scripts/launchd ~/.claude/skills/janitor-status ~/.claude/skills/janitor-stop
```

Run `./install-module --remove agent-janitor` to take the `SessionEnd` entry out of `settings.json`.

## Cautions

- **Deleted files are gone.** Copy anything you want to keep out of a session temp folder within 2 days.
- **`/janitor-stop` does not turn off the session-end hook.** If you added it, remove its `SessionEnd` entry too.
- **The log is `~/.claude/logs/agent-janitor.log`.**
- **`/janitor-status` mentions `gearbox deploy`,** a tool that you do not need. Ignore those lines.
