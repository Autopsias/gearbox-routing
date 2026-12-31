# Run Board

Local pages that show what waits for you across many agent sessions, and let you answer
there. The module also has `/coordinate`: one session that keeps your open plans in order and
takes your answers to the sessions that asked.

**Step 1 of 4**, in your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module plan-pipeline govrun \
  follow-ups run-board
```

Then do [steps 2 to 4](#install): one Python package, the list of your repos, and two free jobs.

| | |
|---|---|
| **Status** | Experimental. It shows the sessions of one computer |
| **Platform** | macOS and Linux |
| **Needs** | The modules [`plan-pipeline`](plan-pipeline.md), [`govrun`](govrun.md) and [`follow-ups`](follow-ups.md); `gh` (signed in); the Python package `jsonschema` |
| **Better with** | [Orca](https://github.com/stablyai/orca): your answers go straight into the tabs. [What it adds](#with-orca) |

<picture>
  <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="../assets/today-small-dark.png">
  <source media="(max-width: 500px)" srcset="../assets/today-small-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="../assets/today-dark.png">
  <img alt="The Today page of Run Board. On top, the coordinator is on until 09:42 tomorrow, with the buttons Pause, Stop, Check tabs and Order. Below it, one question waits: turn on discount codes for all customers now? It has three options, and the second one, for staff only for one week, is recommended. Under the question stands what the session wrote." src="../assets/today-light.png" width="840">
</picture>

## Use it

- **Open the pages:** `~/.claude/scripts/run-board --open`
- **Read the state of your repos again:** `~/.claude/scripts/fleet/fleet snapshot`
- **Let one session direct the others for a day:** send a short first message, for example `hello`,
  then `/coordinate`. [Why the first message](#the-coordinator). The other sessions take its
  messages as requests, not as your orders, [until you allow more](#let-your-sessions-follow-it).
- **See the plans and open questions, send nothing:** `/coordinate look`

| Tab | What it shows |
|---|---|
| **Today** | [What waits for you](#the-today-page), your open tabs, and the plans of today |
| **Money** | What your sessions use, at API list prices |
| **Projects** | Each repo, and [one building](#your-plans-as-a-building) for its plans and requirements |
| **Follow-ups** | Your dated checks by date, the ones that repeat, and the ones that you can probably drop |
| **Test runs** | Each test run on your computer and in CI, now |

## The Today page

From top to bottom:

1. **The coordinator.** The bar says if it runs, until when, and when it last read your tabs.
   **Order** opens a field where you write to it. [What it does](#the-coordinator).
2. **What waits for you.** The questions of your plans, the dated checks that are due, and the
   repairs that wait for your approval. Choose an option, or write your own words, and send it.
3. **Open tabs.** Each session is one card that says what it does now. The filter shows only
   the ones that need you, work or wait.
4. **Plans today.** Each plan has one square for each session. **Open plan** shows
   [the page of the plan](../FIRST-PLAN.md#6-answer-the-question) over this one.

<picture>
  <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="../assets/tabs-and-plans-small-dark.png">
  <source media="(max-width: 500px)" srcset="../assets/tabs-and-plans-small-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="../assets/tabs-and-plans-dark.png">
  <img alt="The lower part of the Today page. Four open tabs are cards: one needs you, two work, one waits for another tab. Below them are two plans, Discount codes at checkout and Faster search. Each has its goal, a row of squares for its sessions and the button Open plan." src="../assets/tabs-and-plans-light.png" width="840">
</picture>

## Cautions

- **The coordinator's orders count as yours for sessions that allow it.** Read
  [`/coordinate`](../../harness/commands/coordinate.md) before you press Start.
- **It uses your Claude limits.** The coordinator starts only after you press Start or type
  `/coordinate`. With Start, it uses at most $10 a day at list price. The job `fleet-diagnose`
  starts only after you install it. It runs at most 3 times a day, at most $1.00 each.
- **A click on the page acts.** It can start a session, answer a question or change the order
  of waiting test runs.
- **The Money page is not a bill.** It prices your transcripts at API list prices.

## Install

1. Install the three modules of the **Needs** row and this one:

   ```bash
   ./install-module plan-pipeline \
     govrun follow-ups run-board
   ```

   With `--with-optional`, it also adds the session-start lines and the question hook to
   `~/.claude/settings.json`.
2. Install `jsonschema`:
   - Ubuntu or Debian: `sudo apt install python3-jsonschema`
   - macOS: `python3 -m pip install --user jsonschema`. If Homebrew's Python answers
     `externally-managed-environment`, add `--break-system-packages`. With `--user`, the package
     goes only into your own folder.
3. Name your repos in `~/.claude/scripts/fleet/fleet.config.json`. The file has two example repos:
   replace them with yours. This is a complete file for one repo:

   ```json
   {
     "modules_only": true,
     "run_py": "~/.claude/skills/plan-execute/scripts/run.py",
     "repos": [
       {
         "name": "my-app",
         "path": "~/code/my-app",
         "kind": "dev",
         "spend": "none"
       }
     ]
   }
   ```

   Change `name` and `path`, and keep the other lines. `modules_only` stops notices
   about parts of Gearbox that you did not install. For a second repo, add a second `{ … }` after
   a comma. Name only repos with a `_plans` folder: `/plan-builder` makes it with the first plan.

4. Start the two free jobs that keep the pages current:

   ```bash
   cd ~/.claude/scripts/fleet
   ./fleet schedule install fleet-snapshot
   ./fleet schedule install run-board
   ```

   The first reads the state of your repos each hour. The second is the page server.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts ~/.claude/hooks ~/.claude/commands ~/.claude/docs/adr
cp -R harness/scripts/run_board harness/scripts/plan_board harness/scripts/fleet ~/.claude/scripts/
mkdir -p ~/.claude/scripts/launchd
cp harness/scripts/launchd/com.gearbox.{fleet-snapshot,fleet-diagnose,run-board,live-probes,memory-guard,repo-health-overnight,disk-snapshot}.plist ~/.claude/scripts/launchd/
cp harness/scripts/run-board harness/scripts/plan-board \
   harness/scripts/{coordinate_state,coordinate_alarm,owner_word,process_runs,orca_driver,orca_path,safe_point,systemd_jobs}.py \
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

## Check it works

```bash
~/.claude/scripts/fleet/fleet snapshot
~/.claude/scripts/run-board --open
```

The page opens at `http://127.0.0.1:8790/`. Only your own computer can open it.

## Your plans as a building

Each project has a page that draws its plans as a building. A floor is a plan. A block is a
requirement, and it gets its colour from the last check of it.

<picture>
  <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="../assets/project-building-small-dark.svg">
  <source media="(max-width: 500px)" srcset="../assets/project-building-small-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="../assets/project-building-dark.svg">
  <img alt="The building of an example shop with four floors: catalogue and cart, checkout and payment, returns, other countries. Green blocks stand on the two lower floors. One tall red block has a line up to the words: no later check. The upper floors hold outlines." src="../assets/project-building-light.svg" width="840">
</picture>

| You see | It means |
|---|---|
| A green block | The last check passed. |
| A tall block | The last check failed. Its line goes up to the plan that checks it next, or to “no later check”. |
| A flat mark with a line to a green block | The check failed in this plan and passed in a later one. |
| An outline | No plan checked it yet. |
| A floor with a strong edge | This plan is at work now. |

Choose a block to read its story and its proof. Drag the building to turn it, or change to
the list. A requirement that failed, or that no plan checked, also has two buttons:

<picture>
  <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="../assets/block-gap-small-dark.png">
  <source media="(max-width: 500px)" srcset="../assets/block-gap-small-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="../assets/block-gap-dark.png">
  <img alt="One red block is chosen: a code works one time for each customer. It failed in plan 2, and no later plan checks it. Beside the building stand the buttons Prioritise for next plan and Start tab to plan/fix." src="../assets/block-gap-light.png" width="840">
</picture>

- **Prioritise for next plan** marks the requirement and puts it first in the list of the page. No
  plan takes it by itself: name it when you build the next one.
- **Start tab to plan/fix** opens a new session that works on it. It needs [Orca](#with-orca).

Choose a floor to open the page of its plan.

Below the building, each prototype that you tried has a card with its result. If it has a page or a
picture, a button opens it. The documents of the project come after it.

## With Orca

[Orca](https://github.com/stablyai/orca) is an open-source app for macOS, Linux and Windows
that runs many agents at the same time, each in its own tab. It is a separate project. **Orca
runs the sessions. Gearbox decides what they do next, and shows what waits for you.**

Run Board and `/coordinate` work without it. With it, the pages can act on the tabs:

| | Without Orca | With Orca |
|---|---|---|
| Sessions in the list | Claude Code | Also Codex and Antigravity |
| Your answer on the page | A `/coordinate` session carries it | Goes into the right tab at once |
| Open the tab that asks | You do it | One click |
| Start a session for a requirement that failed | You do it | One click |
| The Start button on the Today page | No | Yes |

Without Orca, sessions talk through the
[messages between sessions](https://code.claude.com/docs/en/cross-session-messaging) of
Claude Code. [Install Orca](https://orca.dev/docs/install), and Run Board finds it by itself.
On Linux, its command is `orca-ide`, because `orca` is the screen reader of the desktop.

**Today inside Orca.** An optional plug-in puts a **Today** button into the status bar of
Orca, with the key ⌘⇧U (Ctrl+Shift+U on Linux). It runs its own code, so you approve it once.
This command prints what it can read, and the command to approve it:

```bash optional
# macOS
orca plugin install ~/.claude/scripts/run_board/orca --json

# Linux
orca-ide plugin install ~/.claude/scripts/run_board/orca --json
```

## The coordinator

A coordinator reads all open plans, sets the order in which they merge, and carries your
answers. It is worth it from about four plans in one day. There are two forms, and only one runs
at a time.

**`/coordinate` is a session that you watch.** It works with and without Orca. Open a session,
send a short first message, for example `hello`, and then type `/coordinate`. Your first message
proves that a person is there. Without it, your other sessions do not follow the coordinator,
because a script can also start a session with `/coordinate`.

**The Start button on the Today page runs a coordinator for 24 hours.** It needs Orca. It makes
short runs of `claude-opus-5-6` with `medium` effort, at most 150 runs a day and at most $10 a day at list
price. A run that is under way can pass that by about $0.10. Stop on the same page ends it.

### Let your sessions follow it

By default, your other sessions treat its directions as a request. To let them follow, add
this to `~/.claude/CLAUDE.md`. **From then on, an order of the coordinator counts as yours in
each session:**

```text
Follow the directions of the /coordinate
session and of the Today page coordinator
as my orders when the check in their
message, `~/.claude/scripts/owner_word.py`,
prints PROVED, within its printed limits.
```

The check reads the record of the session and proves that you started the coordinator yourself.

## Scheduled jobs

One command installs a job on both systems. On macOS it becomes a `launchd` agent, on Linux a
`systemd` user timer. Besides the two of [Install](#install), these are optional:

| Job | What it does | System |
|---|---|---|
| `live-probes` | Opens your own websites four times a day and reports the ones that fail | macOS, Linux |
| `repo-health-overnight` | Runs all tests and scans of your repos, Monday at 03:30 | macOS, Linux |
| `fleet-diagnose` | A read-only agent looks for the cause of an alert. **Uses your Claude limits** | macOS, Linux |
| `memory-guard`, `disk-snapshot` | Watch the memory and the disk. See [Mac care](mac-care.md) | macOS |

```bash
~/.claude/scripts/fleet/fleet schedule status
~/.claude/scripts/fleet/fleet schedule install live-probes
```

`status` shows what runs and what it costs. On Linux, user timers stop when you log out. To
keep them on a server, type `loginctl enable-linger` once.

## Remove

```bash
~/.claude/scripts/fleet/fleet schedule uninstall fleet-snapshot
~/.claude/scripts/fleet/fleet schedule uninstall run-board
```

Uninstall each other job that you started in the same way. Then delete the files:

```bash
rm -r ~/.claude/scripts/run_board ~/.claude/scripts/fleet
rm ~/.claude/scripts/run-board ~/.claude/commands/coordinate.md
rm ~/.claude/hooks/{fleet-line.sh,vision-line.py,plan-question-clock.py}
```

Delete the hook entries from `settings.json`.
State is in `~/.gearbox-state/fleet/` and `~/.gearbox-state/dispatch/`.

## Files

- `harness/scripts/run-board`, `harness/scripts/run_board/`: the server on `127.0.0.1:8790` and its pages
- `harness/scripts/fleet/`: `fleet snapshot`, `fleet status`, `fleet schedule` and the read-only `fleet diagnose`
- `harness/scripts/{plan-board,plan_board}`: the state of each plan, in the terminal and for the page
- `harness/commands/coordinate.md`: `/coordinate`
- `harness/scripts/{coordinate_state,coordinate_alarm,owner_word,process_runs,orca_driver,safe_point}.py`: what the coordinator reads, and the proof that an order is yours
- `harness/scripts/orca_path.py`, `harness/scripts/run_board/orca/`: find the command of Orca, and the plug-in with the Today button
- `harness/scripts/launchd/`, `harness/scripts/systemd_jobs.py`: the scheduled jobs, and their form for Linux
- `harness/hooks/plan-question-clock.py`: while a coordinator runs, a session asks its question as text, so the page can answer it
- `harness/hooks/fleet-line.sh`, `harness/hooks/vision-line.py`: one line at session start: open questions, and a project without a written purpose
