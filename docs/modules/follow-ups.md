# Follow-up ledger (`/followups`)

One list of dated checks that outlive the session that made them. A timer inside
Claude Code dies with its session. In the original setup, 70 of 174 timers that
were due more than 6 hours ahead never ran. This ledger keeps each check in a file, with what to
run and what "done" means, so a fresh session can do it on the day.

| | |
|---|---|
| **Status** | Optional · stable — has its own tests |
| **Platform** | macOS, Linux. Python standard library only. |
| **Needs** | A daily start of the runner, if you want the checks to run by themselves (see below). The page `http://127.0.0.1:8790/followups` comes with [Run Board](run-board.md). |

## What you get

- `harness/scripts/followup.py` — the ledger: `add`, `list`, `due`, `close`, `defer`, `edit`, `drop`. It locks the file.
- `harness/skills/followups/SKILL.md` — `/followups`: shows what waits for you, books a check, takes your answer.
- `harness/hooks/followup-guard.py` — refuses a session timer that is due more than 6 hours ahead, and names the ledger command to use.

## Install

```bash
mkdir -p ~/.claude/scripts ~/.claude/skills ~/.claude/hooks
cp harness/scripts/followup.py ~/.claude/scripts/
cp -R harness/skills/followups ~/.claude/skills/
```

Optional — the guard (add `--with-optional`). `./install-module follow-ups` adds this to `~/.claude/settings.json` for you. By hand: add the entry to the matching list under `"hooks"`, and keep your own entries.

```bash optional
cp harness/hooks/followup-guard.py ~/.claude/hooks/
```

```json optional
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "CronCreate", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/followup-guard.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 5}]}
    ]
  }
}
```

**The daily runner.** Nothing runs a check until you schedule it. Once a day, let any
scheduler (cron, launchd, or an Orca automation) do two things:

1. Run `python3 ~/.claude/scripts/followup.py due --quiet`. Exit code 0 means that a check is due.
2. If so, start `claude -p "Run: python3 ~/.claude/scripts/followup.py prompt — and do what it says."`

`followup.py prompt` prints the rules of the runner: it only reads and measures, and it
asks you when a check needs a change.

## Check it works

```bash
python3 ~/.claude/scripts/followup.py list
```

Then type `/followups`.

## Remove

```bash
rm ~/.claude/scripts/followup.py ~/.claude/hooks/followup-guard.py
rm -r ~/.claude/skills/followups
```

Delete the `followup-guard` entry from `settings.json`. Your list is in
`~/.gearbox-state/followups/`; delete it when you no longer need it.

## Cautions

- `followup.py notify` can send one email a day through AWS SNS. It sends nothing
  until you set a topic.
- Give the runner read rights only. Its written rules forbid changes, but a rule is
  not a lock.
