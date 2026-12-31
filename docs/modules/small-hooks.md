# Small hooks

Makes Claude report subagents that run long, and records which skills and instruction files you use.
The installer adds only the first hook, the agent reminder. You add the others by hand.

| Hook | What you see | When it helps | Who can skip it |
|---|---|---|---|
| `agent-elapsed-nag.py` | Claude reports the elapsed time of a long subagent or background command, and a cheaper option | You start long subagents or long commands | You run only short tasks |
| `routing-cadence-check.py` | A line at session start when a review is overdue | You keep routing records or review your own usage | You do neither |
| `skill-usage-log.py` | Nothing on screen. One log line for each skill call | You want to remove or tune skills | You have few skills |
| `instructions-inventory.py` | Nothing on screen. One log line for each instruction file that loads | You want to trim `CLAUDE.md` and rules | You do not plan to trim them |

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module small-hooks
```

| | |
|---|---|
| **Status** | See the table above |
| **Platform** | macOS or Linux, with `python3` |
| **Needs** | `python3`. `instructions-inventory.py` also needs the [compaction](compaction.md) module. |

## Use it

**Agent reminder.** At the first background subagent or command of a session, Claude is told to set a timer.
After 30 minutes, and again each further 30 minutes, Claude gets a line that starts like this:

```text
[cost] The oldest open dispatch has been running N minutes
```

It asks Claude to say how long the work has run and what it does, without waiting for your question.
When Claude's reply names a wait of 10 minutes or more for a background command and no timer is set, the hook stops the turn from ending. It asks for a timer once for each command.

**Review reminder.** It can print lines such as `last whole-history review: 45 days ago — run /insights, then /myusage-self-assessment`.
It reads the review date from `~/.dyno/last-whole-history-review`, or else from `~/.claude/reflection-notes.md`.
It also warns about large instruction files, old reviews and a model with no price row.
Its routing reminder needs records under `~/.claude/evals/routing/`, which this repo does not ship.

**Logs.** `skill-usage-log.py` writes to `~/.gearbox-state/skills/usage.ndjson`.
`instructions-inventory.py` writes to `~/.gearbox-state/compaction/instructions.ndjson`.
For totals, run:

```bash
python3 ~/.claude/hooks/instructions-inventory.py summary
```

## Cautions

- **Removing this module can also remove a guard of the [plan pipeline](plan-pipeline.md).** One `Stop` entry holds both `turnend-guard.py` and `agent-elapsed-nag.py`. `./install-module --remove` for either module removes the whole entry. To keep the other module, add its command again by hand.
- **The reminder is text for Claude.** It mentions a rule in `CLAUDE.md` that your file may not have.

## Install

`./install-module small-hooks` does the whole install. They install only `agent-elapsed-nag.py`.
For another hook, copy its file to `~/.claude/hooks/` and copy its entry from `harness/settings.json`.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/hooks
cp harness/hooks/agent-elapsed-nag.py ~/.claude/hooks/
```

Add each entry to the matching list under `"hooks"` in `~/.claude/settings.json`, and keep your own entries.

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/agent-elapsed-nag.py\"; [ -f \"$p\" ] || exit 0; in=$(cat); n(){ case \"$in\" in *'\"tool_name\":\"Agent\"'*|*'\"tool_name\":\"Task\"'*|*'\"tool_name\":\"Workflow\"'*|*'\"tool_name\":\"SendMessage\"'*|*run_in_background*) return 0;; *'\"tool_name\":\"'*) ;; *) return 0;; esac; case \"$in\" in *'\"session_id\":\"'*) ;; *) return 0;; esac; local d=\"${CLAUDE_AGENT_NAG_ROOT:-$HOME/.gearbox-state/agent-nag}\" s=${in#*\\\"session_id\\\":\\\"} b= j=; s=${s%%\\\"*}; case \"$s\" in ''|*[!A-Za-z0-9_-]*) return 0;; esac; { read -r b <\"$d/$s.bash.json\"; } 2>/dev/null; { read -r j <\"$d/$s.json\"; } 2>/dev/null; [ -z \"$b\" ] || [ \"$b\" = '{}' ] || return 0; case \"$j\" in ''|*'\"starts\": []'*) return 1;; esac; return 0; }; n || exit 0; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; printf '%s' \"$in\" | python3 \"$p\" pre; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; exit $s", "timeout": 15}]}
    ],
    "SubagentStop": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/agent-elapsed-nag.py\"; [ -f \"$p\" ] || exit 0; python3 \"$p\" stop", "timeout": 5}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/turnend-guard.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10, "statusMessage": "Turn-end guard: open plan work?"}, {"type": "command", "command": "p=\"$HOME/.claude/hooks/agent-elapsed-nag.py\"; [ -f \"$p\" ] || exit 0; python3 \"$p\" stopbg", "timeout": 5}]}
    ]
  }
}
```

The `PreToolUse` entry matches every tool (`*`) on purpose. The hook must see each tool call to notice the elapsed time.

</details>

## Check it works

```bash
python3 harness/hooks/test_agent_elapsed_nag.py
```

It prints `agent-elapsed-nag self-check: all assertions passed`.
The other tests are `bash harness/hooks/test_skill_usage_log.sh` and `python3 -m pytest harness/hooks/test_instructions_inventory.py`.

## Remove

Run `./install-module --remove small-hooks` to take the hook's entries out of `settings.json`. Then delete the file:

```bash
rm ~/.claude/hooks/agent-elapsed-nag.py
rm -rf ~/.gearbox-state/agent-nag
```

## Files

All files are in `harness/hooks/`. The `settings.json` entries for all four are in `harness/settings.json`.

- `agent-elapsed-nag.py`: `PreToolUse`, `SubagentStop`, `Stop`
- `routing-cadence-check.py`: `SessionStart` (uses `harness/scripts/dyno_paths.py` when present)
- `skill-usage-log.py`: `PreToolUse` on `Skill`
- `instructions-inventory.py`: `InstructionsLoaded`
