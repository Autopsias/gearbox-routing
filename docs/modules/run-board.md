# Run Board (`run-board`, `fleet`, `/coordinate`)

Local pages for a day with many sessions. **Today** shows what waits for you: open
questions of plans, checks that ended, repairs that need a yes. **Test runs** shows each
test run on your Mac and in CI, now. **Projects**, **Money** and **Follow-ups** show the
state of your repos, what you spend, and your dated checks. You can answer a question on
the page, and a coordinator can carry the answer to the session that asked.

Two names on this page: **First Mate** (`fleet`) is the hourly collector that writes the
state of your repos to one file. A **coordinator** is a short Claude run that orders the
open plans and passes on your answers. It works only after you press Start.

| | |
|---|---|
| **Status** | Optional · experimental — built for one person on one Mac |
| **Platform** | **macOS only** for the scheduled jobs. The pages themselves run anywhere with `python3`. |
| **Needs** | The [plan pipeline](plan-pipeline.md), [machine governor](govrun.md) and [follow-up ledger](follow-ups.md) modules, `gh` (signed in), and `pip install jsonschema`. The [Orca](https://github.com/stablyai/orca) app for everything that opens or answers a tab, the coordinator included. Without Orca you can read the pages, but not answer from them. |

## What you get

- `harness/scripts/run-board` and `harness/scripts/run_board/` — the server on `127.0.0.1:8790` and its pages.
- `harness/scripts/fleet/` — `fleet snapshot`, `fleet status`, `fleet schedule`, and the read-only `fleet diagnose`.
- `harness/scripts/{plan-board,plan_board}` — the state of each plan, in the terminal and for the page.
- `harness/commands/coordinate.md` — `/coordinate`: a session that does the coordinator's work for one day.
- `harness/scripts/{coordinate_state,coordinate_alarm,owner_word,orca_driver,safe_point}.py` — what the coordinator reads, and the proof that an order is yours.
- `harness/hooks/plan-question-clock.py` — while a coordinator runs, a session asks its question as text, so the page can answer it.
- `harness/hooks/fleet-line.sh` and `harness/hooks/vision-line.py` — one line at session start: open questions, and a project without a written purpose.

## Install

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

Then write your own repos in `~/.claude/scripts/fleet/fleet.config.json`.

Optional — the session-start lines and the question hook (add `--with-optional`). `./install-module run-board` adds this to `~/.claude/settings.json` for you. By hand: add each entry to the matching list under `"hooks"`, and keep your own entries.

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

- The page listens on `127.0.0.1` only. A click can start a session, answer a question
  and change the order of waiting test runs.
- The coordinator and `fleet diagnose` start Claude runs, which use your limits. Neither
  starts until you press Start or install its job. `fleet schedule status` shows the cost of
  the paid job, and `docs/adr/0003-alert-diagnosis-agent.md` holds its daily cap.
- The coordinator's orders count as yours for the other sessions. Read
  `/coordinate` before you press Start.
- The Money page prices your transcripts at API list prices. It is not a bill.
