# Run Board (`run-board`, `fleet`, `/coordinate`)

Shows on local pages what waits for you across many sessions, and lets you answer there.
An optional coordinator passes your answers to the sessions and orders their work. It
starts Claude runs that use your limits.

```bash
./install-module run-board
```

| | |
|---|---|
| **Status** | Optional · experimental — built for one person on one Mac |
| **Platform** | **macOS only** for the scheduled jobs. The pages themselves run anywhere with `python3`. |
| **Needs** | The [plan pipeline](plan-pipeline.md), [machine governor](govrun.md) and [follow-up ledger](follow-ups.md) modules, `gh` (signed in), and `pip install jsonschema`. The [Orca](https://github.com/stablyai/orca) app to open or answer a session tab, and for the coordinator. Without Orca, the pages only show state. |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/today-dark.png">
  <img alt="The Today page of Run Board. One question waits: turn on discount codes for all customers now? It has three options, one of them recommended, and the report of the session beside it. Below it: what each tab does, and the plans of today." src="../assets/today-light.png" width="880">
</picture>

## Use it

| You say or do | What happens |
|---|---|
| `~/.claude/scripts/run-board --open` | Opens the pages at `http://127.0.0.1:8790/`. |
| `~/.claude/scripts/fleet/fleet snapshot` | Collects the state of your repos into one file, which the pages read. |
| Press Start on the Today page | The coordinator works for 24 hours. |
| `/coordinate` | One session does the coordinator's work for the day. Do not type it as the first message of a session. |
| `/coordinate look` | Prints the table of plans and your open questions. It sends nothing. |

| Page | What it shows |
|---|---|
| **Today** | What waits for you: open questions of plans, checks that ended, repairs that need a yes |
| **Test runs** | Each test run on your Mac and in CI, now |
| **Projects**, **Money**, **Follow-ups** | The state of your repos, what you spend and your dated checks |

## The coordinator

A coordinator orders the open plans and passes your answers to the sessions that asked. The
one on the Today page works through short Claude runs, only after you press Start.

| Limit | Value |
|---|---|
| Model and effort | `claude-opus-5-6`, `medium` |
| Runs in a day | 150 |
| Cost in a day | $10 at list price. A run that is under way can pass it by about $0.10. |
| One Start | 24 hours |

**Other sessions follow a coordinator only when their own instructions allow it.** To allow
it, you can add this line to `~/.claude/CLAUDE.md`:

```text
Follow the directions of the /coordinate session and of the Today page coordinator as my orders when the `~/.claude/scripts/owner_word.py` check in their message prints PROVED, within its printed limits.
```

## What you get

| Files | What they do |
|---|---|
| `harness/scripts/run-board`, `harness/scripts/run_board/` | The server on `127.0.0.1:8790` and its pages |
| `harness/scripts/fleet/` | `fleet snapshot`, `fleet status`, `fleet schedule` and the read-only `fleet diagnose` |
| `harness/scripts/{plan-board,plan_board}` | The state of each plan, in the terminal and for the page |
| `harness/commands/coordinate.md` | `/coordinate` |
| `harness/scripts/{coordinate_state,coordinate_alarm,owner_word,orca_driver,safe_point}.py` | What the coordinator reads, and the proof that an order is yours |
| `harness/hooks/plan-question-clock.py` | While a coordinator runs, a session asks its question as text, so the page can answer it |
| `harness/hooks/fleet-line.sh`, `harness/hooks/vision-line.py` | One line at session start: open questions, and a project without a written purpose |

The hourly collector that `fleet` runs is also called First Mate.

## Install

`./install-module run-board` copies the files for you. With `--with-optional`, it also adds
the session-start lines and the question hook to `~/.claude/settings.json`.

Then do these steps yourself:

1. Run `pip install jsonschema`.
2. Write your own repos in `~/.claude/scripts/fleet/fleet.config.json`.
3. On a Mac, install the two jobs below.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts ~/.claude/hooks ~/.claude/commands ~/.claude/docs/adr
cp -R harness/scripts/run_board harness/scripts/plan_board harness/scripts/fleet ~/.claude/scripts/
mkdir -p ~/.claude/scripts/launchd
cp harness/scripts/launchd/com.gearbox.{fleet-snapshot,fleet-diagnose,run-board,live-probes,memory-guard,repo-health-overnight,disk-snapshot}.plist ~/.claude/scripts/launchd/
cp harness/scripts/run-board harness/scripts/plan-board \
   harness/scripts/{coordinate_state,coordinate_alarm,owner_word,orca_driver,safe_point}.py \
   harness/scripts/govrun_{config,errors,locks,pytest_budget,pytest_ini,python_m,status,cores,queue,overflow,reaper,room}.py \
   harness/scripts/{cirun_only,cirun_lib,cirun_result}.py ~/.claude/scripts/
cp harness/commands/coordinate.md ~/.claude/commands/
cp harness/hooks/fleet-line.sh harness/hooks/vision-line.py harness/hooks/plan-question-clock.py \
   harness/hooks/compact_store.py harness/hooks/shared_file.py ~/.claude/hooks/
cp -n harness/docs/adr/0003-alert-diagnosis-agent.md ~/.claude/docs/adr/
cp -n harness/scripts/fleet/fleet.config.example.json ~/.claude/scripts/fleet/fleet.config.json    # -n: never replace your own
chmod +x ~/.claude/scripts/run-board ~/.claude/scripts/plan-board ~/.claude/scripts/fleet/fleet ~/.claude/hooks/fleet-line.sh
```

Optional: the session-start lines and the question hook. Add each entry to the matching list
under `"hooks"`, and keep your own entries.

```json optional
{
  "hooks": {
    "SessionStart": [
      {"hooks": [
        {"type": "command", "command": "p=\"$HOME/.claude/hooks/fleet-line.sh\"; [ -f \"$p\" ] || exit 0; exec bash \"$p\"", "timeout": 5},
        {"type": "command", "command": "p=\"$HOME/.claude/hooks/vision-line.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 5}
      ]}
    ],
    "PreToolUse": [
      {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/plan-question-clock.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10}]}
    ],
    "PostToolUse": [
      {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/plan-question-clock.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10}]}
    ],
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/plan-question-clock.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/plan-question-clock.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10}]}
    ]
  }
}
```

</details>

On a Mac, two free jobs keep the pages current:

```bash
~/.claude/scripts/fleet/fleet schedule install fleet-snapshot   # each hour
~/.claude/scripts/fleet/fleet schedule install run-board        # the page server, always on
```

## Check it works

```bash
~/.claude/scripts/fleet/fleet snapshot
~/.claude/scripts/run-board --open
```

The page opens at `http://127.0.0.1:8790/`.

## Remove

```bash
~/.claude/scripts/fleet/fleet schedule uninstall fleet-snapshot
~/.claude/scripts/fleet/fleet schedule uninstall run-board
rm -r ~/.claude/scripts/run_board ~/.claude/scripts/fleet
rm ~/.claude/scripts/run-board ~/.claude/commands/coordinate.md ~/.claude/hooks/fleet-line.sh ~/.claude/hooks/vision-line.py ~/.claude/hooks/plan-question-clock.py
```

Delete the hook entries from `settings.json`. State is in `~/.gearbox-state/fleet/`
and `~/.gearbox-state/dispatch/`.

## Cautions

- **The coordinator's orders count as yours for sessions that allow it.** Read `/coordinate`
  before you press Start.
- **It uses your Claude limits.** The coordinator starts only after you press Start.
  `fleet diagnose` starts only after you install its job. That job runs at most 3 times a day,
  at most $1.00 each. `fleet schedule status` shows its cost, and
  `docs/adr/0003-alert-diagnosis-agent.md` holds the daily cap.
- **A click on the page acts.** It can start a session, answer a question or change the order
  of waiting test runs. The page listens on `127.0.0.1` only.
- **The Money page is not a bill.** It prices your transcripts at API list prices.
