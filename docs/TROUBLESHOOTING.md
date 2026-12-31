# Troubleshooting

Find the words that you see on your screen. Each entry says what they mean and what to do.
Use your browser's find (Ctrl+F or Cmd+F).

[Install](#install) · [A command was refused](#a-command-was-refused) ·
[Plans](#plans) · [Routing](#routing) · [Run Board and remote tests](#run-board-and-remote-tests) ·
[Ask for help](#ask-for-help)

## Install

### The new command or skill does not appear

Claude Code reads new parts only at the start of a session. Start a new session.

If it is still missing, look for the file, for example
`~/.claude/skills/repo-health/SKILL.md`. When the file is not there, run
`./install-module <name>` again and read its output. Lines under `skipped (optional…)` need
`--with-optional`. Lines under `run these yourself` are for you to run.

### `no module named '…'`

The name is the file name of the card. `./install-module --list` shows all names.

### `settings.json is not valid JSON (…); fix it first, nothing was changed`

Your settings file has an error from before. Run `/doctor` in Claude Code to find it. Then
install again.

### `FATAL: target home resolves to your real …`

`install.sh` does not write to a real home by accident. If you want that, add
`--i-understand-this-mutates-live-home`. To try it first, leave out `--target-home`.

### `FATAL: existing target model-routing.yaml (version …) is >= this package's`

Your policy file has a higher version, or you removed the word `EXAMPLE` from it. The installer
keeps such a file.

To keep your policy and update the rest, give your own file as the policy. For Claude Code with
Anthropic models:

```bash
./install.sh --target-home "$HOME/.claude" --provider anthropic \
  --profile "$HOME/.claude/claude/model-routing.yaml" \
  --i-understand-this-mutates-live-home
```

For another agent or another company, change the folder in both places, and the provider.

To replace it, run your install command again with `--force`. The old file gets a copy first.

### The status line is empty

It needs `jq`. Run `jq --version`. The `5h` and `7d` parts show only on Pro and Max plans,
after the first answer of a session.

### I want my old settings back

`install-module` saves a copy of your settings before each change. List the copies. The end of each
name is the date and the time:

```bash
ls ~/.claude/settings.json.bak-*
```

**The copy does not have what you changed after that time.** So look at the difference first, with
the name of your copy:

```bash
cd ~/.claude
diff settings.json.bak-20261230082043 settings.json
```

To get only your old status line back, copy its `statusLine` part into `settings.json` by hand. To
put the full copy back:

```bash
cp settings.json.bak-20261230082043 settings.json
```

Your other files are in `~/.claude/gearbox-backups/<time>/`. `install.sh` restores what it
changed with `--uninstall`.

## A command was refused

A hook stops a command before it runs. Your agent reads the reason too, and often finds the
other way itself.

### ``BLOCKED: `git reset --hard` would discard … tracked modification(s)``

You have uncommitted changes that this command deletes for ever. Commit them, or name only
the files to discard. To discard on purpose, start the command with
`GEARBOX_ALLOW_DIRTY_RESET=1`. [Git safety guard](modules/git-safety.md)

### `the guard itself failed, not the command`

The check itself had an error. To protect your work, it refused the command. Run the same
command again. If it
repeats, look for `python3`: `python3 --version`.

### `… is a heavy job and is not wrapped`

The [machine governor](modules/govrun.md) makes heavy test runs take turns. Run the same
command through `~/.claude/scripts/govrun`, as the message shows.

### `govrun: queue timeout, not a test failure` (exit code 75)

Other heavy jobs used the machine for the full waiting time. Your tests did not run. Try
again, or wait without a limit: `~/.claude/scripts/govrun --max-wait 0 <command>`.

### `This timer is due …, more than 6 hours ahead, and dies when this session ends`

A timer inside a session stops with the session. Book the check in the
[follow-up ledger](modules/follow-ups.md), as the message shows.

### `BLOCKED: a dispatched agent may read a plan's _verify_state/, never write it`

A subagent tried to write its own check result, and only the plan runner may do that. The guard
did its work. You do nothing.

## Plans

### `refusing to begin sNN: it waits for the owner's answer`

The plan has a question for you before this session. Answer it in the chat.

### `"action": "rework"`

A check failed, and the session gets another try with the reason. You do nothing. After
the last try the run stops.

### `halted` or `blocked`

Read the reason in the output. Then:

1. Repair the cause, or say what the session must do differently.
2. `/plan-execute <plan> --clear-halt`
3. `/plan-execute <plan>`

**The same session stopped a second time:** the plan waits until your agent reports what the tries
cost. Tell your agent: “Clear the stop with a cost report.”

**A review stopped it a third time:** choose one, and tell your agent which.

- *Accept:* you accept each open point by name and give a reason. The points stay on record, and
  the plan goes on. A failed test cannot be accepted this way.
- *Split:* the session becomes two smaller ones.
- *Escalate:* a stronger model takes it.

### `refusing to acquire the plan lock: … is on …`

The plan folder is on a network drive or in a folder that iCloud, Dropbox or a similar
service syncs. Two runs could damage the plan there. Move the repo to a local folder.

### `Another open session runs this plan`

Go to the session that the message names. Pass `--take-over` only when that session stopped.

### `MACHINE OVERLOADED: …`

The computer has little memory or processor time left. The plan continues, but slowly.
Close other work.

### A review check waits for a person

The `llm-review-*` checks use a second model from another company. They need two tools:
[Codex](https://github.com/openai/codex), and
[`gitleaks`](https://github.com/gitleaks/gitleaks), which looks for secrets before the review
sends your change. Without them, the check waits for you. Install both, or tell your agent to use
only your tests as the check.

## Routing

### `guard: FAIL`

The routing block in `CLAUDE.md` or `AGENTS.md` does not match the policy file. This
happens after an edit by hand.

- **You changed the policy file:** do not run `install.sh` again, because it can replace your
  file. [Write the block again](INSTALL.md#change-the-provider) from your policy.
- **You use the example policy:** run your install command again.

### A warning says that a profile is stale

The date of the last check of the model names is old. Nothing stops. Run
`/routing-update`, or check the names on the page of your provider.
[Providers](PROVIDERS.md)

### The session uses a different model than the table says

The table is for work that goes to subagents. An agent cannot change the model of your own
session. Use `/model` and `/effort`.

## Run Board and remote tests

### Run Board does not open

The address is `http://127.0.0.1:8790/`, on the same computer only. Start it with
`~/.claude/scripts/run-board`. If another program uses the port, add `--port 8799`.

### A button of Run Board does nothing, or a tab does not open

The pages act on tabs through the [Orca](https://github.com/stablyai/orca) app. Without it,
your click is saved, and a running `/coordinate` session carries it to the right session.
[With and without Orca](modules/run-board.md#with-orca)

### `fleet snapshot` says `No module named 'jsonschema'`

Install that package. The [Run Board page](modules/run-board.md#install) has the line for your
system.

### A scheduled job on Linux stops when you log out

`systemd` stops your timers when you log out. Type `loginctl enable-linger` once.

### `cirun` ends with exit code 75

There is no result, so this is not a test failure. The usual cause is that your GitHub
account has no Actions minutes left. [Remote test runs](modules/remote-tests.md)

## Ask for help

Open an [issue](https://github.com/Autopsias/gearbox-routing/issues) with:

- the exact words on your screen
- the module or the command
- your system, and the output of `claude --version` and `git -C <gearbox folder> log -1 --oneline`

Take out private names and paths first. For a security problem, use [SECURITY.md](../SECURITY.md).
