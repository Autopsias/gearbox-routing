# Machine governor (`govrun`)

Makes heavy jobs on one machine take turns, so that parallel test runs do not use all its
memory. You put `govrun` in front of the command. An optional hook refuses a heavy command
that Claude runs without it.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module govrun
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | macOS or Linux (uses `fcntl` record locks) |
| **Needs** | `python3` (standard library only) |

Why take turns: each test worker is a process that uses its own memory. Two sessions that
each start a full parallel suite can fill the memory of a laptop. The system then swaps or
ends processes, and both runs are lost.

## Use it

```bash
~/.claude/scripts/govrun -- pytest -n auto
~/.claude/scripts/govrun --status
```

The first command waits for a free slot, then runs pytest with up to 4 workers. There are
two slots. The second opens only when enough memory is free. While a job waits, it says why:

```text
govrun: queued 0s for a free 'interactive' slot, 0 job(s) ahead. Slot 'shared' held by pid
  4242 (interactive, since 2027-03-02T10:15:00+00:00): pytest. Slot 'second' held by pid 4310
  (interactive, since 2027-03-02T10:16:00+00:00): pytest.
```

Jobs start in the order they arrived. By default a job waits 120 seconds, then stops with
exit code `75`. Nothing ran, and it is not a test failure. Use `--max-wait 0` to wait with no
limit, best in the background. `--class ci` waits with no limit by default.

The second command shows who holds each slot, who waits, and whether the hook is `ARMED`.

## With the hook

The hook is optional. Claude then gets a refusal, with the fix, when it runs:

- a parallel pytest or a `docker build` without `govrun`
- `govrun` with a fixed `-n` above 4
- a pytest run without `-n` when a Mac has less than 2.5 GB of free memory

For example:

```text
machine worker budget: run via `~/.claude/scripts/govrun --remote-ok --max-wait 0 <your
  command>` with run_in_background, ...
```

To run one command anyway, start it with `GOVRUN_BYPASS=1`.

## Cautions

- **`govrun` can end a job that an agent session started.** It does so after 20 minutes of
  run time (45 with `--class ci`), when the same session starts the same command again, or
  when the session is gone. Use `--max-run S` for a longer run. It does not end a job that
  you started yourself.
- **The hook's suggested fix includes `--remote-ok`.** In a repo set up for remote runs, a
  long wait then sends your code to that machine, which can cost money.
- **Copy `governor_parse.py` with the hook.** Without it the hook refuses every Bash command.
- **The hook reads the command text.** A command that only mentions a parallel pytest run can
  be refused, for example in a heredoc with an unquoted delimiter. Quote the delimiter, or
  write the text with an editor tool.
- **A job that asks for more workers than its slot has is refused** (exit code `2`).

## Install

`./install-module govrun` does the whole install. Add `--with-optional` to install the
hook too.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts
cp harness/scripts/govrun harness/scripts/govrun.py \
   harness/scripts/govrun_{config,errors,locks,pytest_budget,pytest_ini,python_m,status,cores,queue,overflow,reaper,room}.py \
   harness/scripts/{cirun_only,cirun_lib,cirun_result}.py ~/.claude/scripts/
mkdir -p ~/.claude/skills/plan-execute/scripts ~/.claude/hooks
cp harness/skills/plan-execute/scripts/safe_json.py ~/.claude/skills/plan-execute/scripts/
cp harness/hooks/shared_file.py ~/.claude/hooks/
chmod +x ~/.claude/scripts/govrun
```

For the optional hook, copy the two files:

```bash optional
mkdir -p ~/.claude/hooks
cp harness/hooks/governor-hook.py harness/hooks/governor_parse.py ~/.claude/hooks/
```

Then add this entry to the matching list under `"hooks"` in `~/.claude/settings.json`, and
keep your own entries:

```json optional
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/governor-hook.py\"; [ -f \"$p\" ] || exit 0; in=$(cat) || { echo \"governor-hook: the check itself failed (could not read the call) - refusing this Bash call.\" >&2; exit 2; }; g=0; printf '%s' \"$in\" | { LC_ALL=C tr -d '\\042\\047\\134' || echo pytest; } | LC_ALL=C grep -qiF -e pytest -e py.test -e docker || g=$?; [ $g -eq 1 ] && exit 0; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; printf '%s' \"$in\" | python3 \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; [ $s -eq 0 ] || { echo \"governor-hook: present but exited $s without rendering a decision - refusing this Bash call. Fix or remove $p.\" >&2; exit 2; }", "timeout": 60, "onFailure": "block"}]}
    ]
  }
}
```

</details>

## Check it works

```bash
~/.claude/scripts/govrun --status
```

It prints the state folder, the slots and their holders, and the enforcement state:
`DISARMED` with the wrapper only, `ARMED` when the hook is installed and wired.

## Settings

The settings file is `~/.machine-governor/config.json`.

| To … | Set |
|---|---|
| Use one slot only | `{"slots": [{"name": "shared", "workers": 4, "classes": ["ci", "interactive"]}]}`, or the same in `GOVRUN_SLOTS` (JSON) |
| Make the hook warn, not refuse | `{"hook_mode": "warn"}` |
| Also wait for a free CPU | `{"cpu_rule": true}` (off by default) |
| Change the number of cores that jobs share (default 10) | `GOVRUN_CORE_BUDGET` |

- All slots together can have at most 8 workers.
- `--cores N` is for a heavy job that is not pytest, such as a video render or a build. It
  takes N cores and no slot.
- A job must size its own threads from `GOVRUN_CORES`. `govrun` does not limit them.
- A pytest run with one process takes one core and no slot.
- `govrun` keeps its locks in `~/.machine-governor`, or in `GOVRUN_STATE_DIR`.

## Long runs on another machine

With [remote test runs](remote-tests.md), a repo can send long test runs away. This needs
`"overflow": true` and a `pytest` target in `.claude/cirun-targets.json`. Then:

- A long run goes there at once. Long means a folder in `long_runs`, or 5 or more test files
  in such a folder.
- With `--remote-ok`, a run that waits more than 300 seconds goes there too.
- `GOVRUN_LOCAL=1` keeps one run on your machine.

Without that file, nothing leaves your machine.

## Remove

Run `./install-module --remove govrun` to take the `PreToolUse` entry out of `settings.json`. Then:

```bash
rm ~/.claude/scripts/govrun ~/.claude/scripts/govrun*.py
rm -f ~/.claude/hooks/governor-hook.py ~/.claude/hooks/governor_parse.py
rm -rf ~/.machine-governor
```

## Files

- `harness/scripts/govrun` and `harness/scripts/govrun.py`: the command.
- `harness/scripts/govrun_*.py`: its required parts, for example the queue, the memory check
  and the job cleanup.
- `harness/hooks/governor-hook.py` and `harness/hooks/governor_parse.py`: the optional hook
  and its command parser. Copy both, or neither.
