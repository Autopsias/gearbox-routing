# Safe refactor

Splits a large file into smaller modules without changing the imports that other code uses,
and runs your tests after each step. An optional hook blocks a write that looks like a file
split, and tells Claude to use this subagent.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module safe-refactor
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `bash` |
| **Needs** | `git` for the subagent's checkpoints; `jq` for the optional hook |

## Use it

| You say | What happens |
|---|---|
| "split this file" | Claude starts the `safe-refactor` subagent. It runs your tests first and stops if they fail |
| "break up `orders.py` into modules" | It keeps a facade (a file that re-exports the moved names), moves code step by step, and tests each step |

At the end you get a report: the new files with their line counts, and the test results
before and after. The changes stay uncommitted.

When the hook is installed and Claude tries to split a file without the subagent, the write
does not happen. Claude gets this message:

```text
Blocked write of _legacy.py in /tmp/x: this looks like a file split that can break tests.
Use the safe-refactor agent instead.
If you are the safe-refactor agent, follow
  agents/references/safe-refactor/facade-pattern.md, which creates this file with mv and cat >
  in Bash.
```

The hook acts on a write of:

- `_legacy.py`, `_legacy.ts`, `_legacy.js`, `internal.py`, `internal.go` or `internal.rs`
- `__init__.py`, `index.ts`, `index.js` or `mod.rs` in a folder that has the same name as a
  source file beside it
- any file in a new folder that has the same name as a `.py` or `.ts` file beside it

The `/code-quality` command and the `repo-health` skill also use this subagent.

## Cautions

- **The hook has no approval step.** The same write is blocked again. Ask Claude to use the
  subagent, or remove the `PreToolUse` entry for that session.
- **With the hook installed and `jq` missing, every Write is refused.**
- **The subagent commits your uncommitted changes to a temporary branch** as a checkpoint.
  On failure it resets to that checkpoint. At the end it deletes the branch. Commit your
  work first, and do not edit the repo while it runs.

## Install

`./install-module safe-refactor` does the whole install. Add `--with-optional` to install
the hook entry in `~/.claude/settings.json` too.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/agents/references ~/.claude/hooks
cp harness/agents/safe-refactor.md ~/.claude/agents/
cp -R harness/agents/references/safe-refactor ~/.claude/agents/references/
cp harness/hooks/safe-refactor-advisory.sh ~/.claude/hooks/
chmod +x ~/.claude/hooks/safe-refactor-advisory.sh
```

For the optional hook, add this entry to the matching list under `"hooks"`, and keep your
own entries:

```json optional
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Write", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/safe-refactor-advisory.sh\"; [ -f \"$p\" ] || exit 0; in=$(cat) || { echo \"safe-refactor-advisory: the check itself failed (could not read the call) - refusing this Write.\" >&2; exit 2; }; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; printf '%s' \"$in\" | bash \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; [ $s -eq 0 ] && exit 0; [ $s -eq 2 ] && exit 2; echo \"safe-refactor-advisory: $p exited $s without a decision - refusing this Write. Fix or remove $p.\" >&2; exit 2", "timeout": 30, "onFailure": "block"}]}
    ]
  }
}
```

</details>

## Check it works

Type `/agents` in Claude Code. The list has `safe-refactor`. To test the hook script:

```bash
echo '{"tool_input":{"file_path":"/tmp/x/_legacy.py"}}' | bash \
    ~/.claude/hooks/safe-refactor-advisory.sh; echo "exit $?"
```

It prints the message above and `exit 2`. A normal path such as `/tmp/x/a.py` prints only
`exit 0`.

## Remove

```bash
rm ~/.claude/agents/safe-refactor.md ~/.claude/hooks/safe-refactor-advisory.sh
rm -r ~/.claude/agents/references/safe-refactor
```

Run `./install-module --remove safe-refactor` to take the `PreToolUse` entry out of `settings.json`.

## Files

- `harness/agents/safe-refactor.md`: the subagent.
- `harness/agents/references/safe-refactor/`: its notes on facades, small steps and problems.
- `harness/hooks/safe-refactor-advisory.sh`: the optional hook. It runs before each Write.
