# Context compaction policy

Keeps Claude Code from compacting your conversation automatically in the middle of your work.
It blocks the automatic compaction until a safer moment, such as the start of your next turn.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module compaction
```

| | |
|---|---|
| **Status** | Experimental. We measured its limits in our own sessions |
| **Platform** | macOS or Linux (uses `fcntl` file locks, which Windows does not have) |
| **Needs** | `python3`. Nothing else. |

## What compaction is

Compaction replaces the older part of a conversation with a short summary, to free room in the context window.
At a bad moment, Claude can lose what it still needs, such as files it just read or the step it was on.

## Use it

You do nothing. The hook sorts each session into one of three types from your prompts.

| Session type | How a session gets it | When the hook blocks an automatic compaction |
|---|---|---|
| planning | A command such as `/plan-builder`, `/plan-harden` or `/grill-me`, `/research`, or words such as "analyse" with no build words | Until the context reaches its limit for this type, or a skill marks a safe point |
| orchestrator | `/plan-execute`, `/epic-dev` or `/repo-health` | While a skill has set a "hold" mark, for example during a batch of plan work |
| default | Everything else | In the middle of a turn, for a limited extra amount of context |

A planning or orchestrator session keeps its type until it ends.
To mark a session as research yourself, start it with `/research` from the [general commands](general-commands.md) module.
That command works only with this hook installed.

The hook always lets a compaction go ahead in these cases:

- You type `/compact`.
- Less than 100,000 tokens are left in the context window.
- The context is still below 20% of the window.
- The hook cannot read the context size.

After a compaction, Claude gets a short note with what the hook knows, for example:

```text
Session type: orchestrator
Active plan: <plan folder>
Current phase: <phase>
Next command: python3 ~/.claude/skills/plan-execute/scripts/run.py plan <plan folder>
```

To turn the hook off without removing it, set `GEARBOX_COMPACT_POLICY=off`.
You can also create the file `~/.gearbox-state/compaction/DISABLED`.

## Cautions

- **It blocks automatic compaction, so your context can grow further than usual.** A long context costs more on each turn.
- **It fails open.** When the hook hits an error, compaction goes ahead. When a module does not import, it prints one line that says it is disabled. `status` and `activation` then exit with code 2.
- **It writes its state outside `~/.claude`,** in `~/.gearbox-state/compaction/`.
- **It knows command names by heart.** Without those skills, it sorts a session by the words of your prompts.

## Install

`./install-module compaction` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/hooks
cp harness/hooks/compact-policy.py \
   harness/hooks/compact_{store,classify,turn,safepoint,reorient,activation,subagent}.py \
   harness/hooks/context_tokens.py harness/hooks/window_trust.py ~/.claude/hooks/
```

Add each entry to the matching list under `"hooks"` in `~/.claude/settings.json`, and keep your own entries.

```json
{
  "hooks": {
    "SessionStart": [
      {"matcher": "compact", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/compact-policy.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" session-start", "timeout": 10}]}
    ],
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/compact-policy.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" prompt", "timeout": 10}]}
    ],
    "PreCompact": [
      {"matcher": "auto", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/compact-policy.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" pre-compact", "timeout": 10}]}
    ],
    "PostCompact": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/compact-policy.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" post-compact", "timeout": 10}]}
    ]
  }
}
```

Each command starts with a file check, so a missing file does no harm.

</details>

## Check it works

1. Start a new Claude Code session and send one prompt.
2. Run `python3 ~/.claude/hooks/compact-policy.py status`.

You see the session type under `policy:` and the lines under `last 5 decisions:`.
The folder `~/.gearbox-state/compaction/policy/` now holds a file for the session.

## Remove

```bash
rm ~/.claude/hooks/compact-policy.py \
   ~/.claude/hooks/compact_{store,classify,turn,safepoint,reorient,activation,subagent}.py \
   ~/.claude/hooks/context_tokens.py ~/.claude/hooks/window_trust.py
rm -rf ~/.gearbox-state/compaction    # optional: the ledger and policy files
```

Run `./install-module --remove compaction` to take the four entries out of `settings.json`.

## Files

- `harness/hooks/compact-policy.py`: the hook and its rules. Subcommands: `prompt`, `pre-compact`, `post-compact`, `session-start`, `safe-point`, `status`, `activation`.
- `harness/hooks/compact_classify.py`: tells planning sessions from the others.
- `harness/hooks/compact_turn.py`: the rule for the start of a turn.
- `harness/hooks/compact_safepoint.py`: writes the "ok" and "hold" marks that some skills set.
- `harness/hooks/compact_subagent.py`: defers compaction inside subagents.
- `harness/hooks/compact_reorient.py`: writes the note after a compaction.
- `harness/hooks/compact_store.py`, `harness/hooks/compact_activation.py`: state files, the off switch, `status` and `activation`.
- `harness/hooks/context_tokens.py`, `harness/hooks/window_trust.py`: read the context size and decide whether to trust it.

The other `compact_*` files and the `test_*` files in `harness/hooks/` are tests. You do not need them.
