# Follow-up ledger (`/followups`)

Keeps your dated checks in one file, so a check does not die with the session that made it.
Each entry says what to run and what "done" means. A daily runner that you schedule can then
do the checks, and it uses your Claude limits.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module follow-ups
```

| | |
|---|---|
| **Status** | Stable — has its own tests |
| **Platform** | macOS, Linux. Python standard library only. |
| **Needs** | A daily start of the runner, if you want the checks to run by themselves (see below). The page `http://127.0.0.1:8790/followups` comes with [Run Board](run-board.md). |

## Use it

| You say | What happens |
|---|---|
| `/followups` | Shows what waits for your decision, the checks due in the next 7 days and the late ones. |
| "Remind me to check the error rate on Friday" | Books the check and replies with its id and date. |
| "A1 for 3f28ce" | Closes that item with your choice. It does the chosen work if this session can. |
| "Move that check to next Monday" | Changes the date. |

## The daily runner

**Nothing runs a check until you schedule it.** Once a day, let a scheduler (cron, launchd,
systemd or an Orca automation) do two things:

1. Run `python3 ~/.claude/scripts/followup.py due --quiet`. Exit code 0 means that a check is due.
2. If so, start `claude -p "Run: python3 ~/.claude/scripts/followup.py prompt — and do what it says."`

`followup.py prompt` prints the rules of the runner. It only reads and measures, and it asks
you when a check needs a change.

## Cautions

- **Give the runner read rights only.** Its written rules forbid changes, but a rule is not a
  lock.
- **`followup.py notify` can send one email a day through AWS SNS.** It is off until you set
  `FOLLOWUP_SNS_TOPIC` to a topic ARN.

## Install

`./install-module follow-ups` copies the ledger and the skill for you. With `--with-optional`,
it also installs the guard and adds it to `~/.claude/settings.json`.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts ~/.claude/skills ~/.claude/hooks
cp harness/scripts/followup.py ~/.claude/scripts/
cp -R harness/skills/followups ~/.claude/skills/
```

Optional: the guard. Add the entry to the matching list under `"hooks"`, and keep your own
entries.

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

</details>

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

## Files

- `harness/scripts/followup.py`: the ledger, with `add`, `list`, `due`, `close`, `defer`,
  `edit` and `drop`. It locks the file.
- `harness/skills/followups/SKILL.md`: `/followups`.
- `harness/hooks/followup-guard.py` (optional): refuses a session timer that is due more than
  6 hours ahead, and names the ledger command to use. A session timer dies with its session.
