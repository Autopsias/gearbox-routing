# General commands

Adds short commands for daily work: commit and push, review a change, explain the last answer again, continue in a new session.
`/pr` alone commits and pushes without asking.
Delete the ones you do not want after the install.

| You want to … | Type | Needs |
|---|---|---|
| Commit and push your work | `/pr` | `git`, `gh`, `jq`, Python 3.11+ |
| Review a change | `/review` | Nothing; `--deep` needs [adversarial review](adversarial-review.md) |
| Understand the last reply | `/wait-what` | Nothing |
| Continue in a new session | `/nextsession` | Nothing |
| Study a topic with a larger context | `/research <topic>` | The [compaction policy](compaction.md) hook |
| Improve your instructions and skills | `/improve` | Python 3 |
| Ask Claude from a GLM session (optional) | `/glm-bridge` | A Claude login |

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module general-commands
```

| | |
|---|---|
| **Status** | Optional |
| **Platform** | Any |
| **Needs** | Python 3 for `/improve`; `git`, `gh` (signed in), `jq` and Python 3.11+ for `/pr`; see the table above |

## Use it

| You type | What comes back |
|---|---|
| `/pr` | It runs `git add -A`, commits with a message from the diff, and pushes. |
| `/pr status`, `/pr sync`, `/pr create`, `/pr merge` | The PR status; the base branch merged in; a new pull request; a merge after all checks pass. |
| `/pr --fast` | A `wip: quick save` commit and a push, with no conflict check. |
| `/review` | Claude Code's built-in `/code-review`. With `--deep`, or with a plan in context, `/adversarial-review`. Only you can start it. |
| `/wait-what` | The last reply again, in plain words. No tools run. |
| `/nextsession [focus]` | A prompt with the goal, state, files and next steps, ready to paste. |
| `/research <topic>` | The work on your topic, with automatic compaction much later. Without the hook the window stays the same. |
| `/improve` | A short numbered list of suggested changes for this conversation, and one question. It changes files after you answer. |
| `/improve full` | The same, over recent sessions too. |
| `/glm-bridge` or "ask Opus" | In a GLM session, the answer of a real Claude model. |

A GLM session is a Claude Code session that runs on z.ai models.

## Cautions

- **`/pr` alone runs `git add -A`, commits and pushes without asking.** Every file that Git does not ignore goes in. Claude can also start it when you say "push changes".
- **`/pr create` needs the [plan pipeline](plan-pipeline.md) scripts.** This module does not copy `land_pr_body.py`.
- **On a public repo, `/pr create` withholds your description.** The script that publishes it writes a fixed sentence as the pull request body.
- **`/glm-bridge` sends your prompt to Anthropic.** It uses your Claude plan. The child process can read files in the current folder.
- **A large context costs more on each turn.** This applies to `/research`.

## Install

`./install-module general-commands` does the whole install. Add `--with-optional` for the GLM bridge, the reminder and its three hook entries.

The Codex version of `/improve` is a step that you do by hand. It is the second block below.

<details>
<summary>Install by hand</summary>

Install the commands and `/improve`:

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/skills ~/.claude/scripts
cp harness/commands/{review,research,wait-what,nextsession,pr}.md ~/.claude/commands/
cp -R harness/references/improve ~/.claude/references/
cp -R harness/skills/improve ~/.claude/skills/
cp harness/scripts/improve_{ask_classes,ask_picks,digest,ledger,evidence,focus,focus_evidence}.py ~/.claude/scripts/
cp harness/scripts/_improve_evidence_store.py harness/scripts/session_scan.py harness/scripts/tool_error_clusters.py ~/.claude/scripts/
mkdir -p ~/.claude/skills/plan-execute/scripts ~/.claude/skills/mods/scripts
cp harness/skills/plan-execute/scripts/{safe_json,shipping_adapter}.py ~/.claude/skills/plan-execute/scripts/
cp harness/skills/mods/scripts/mod_signals.py ~/.claude/skills/mods/scripts/
cp harness/scripts/harvest_hold.py harness/scripts/merge_when_green.py harness/scripts/_workflow_yaml.py harness/scripts/_merge_{attempts,overlap,plan,publish_pr,publish_queue,publish_window}.py ~/.claude/scripts/
```

For Codex, install the Claude files first. The copy does not replace an existing file. Then start a new session and invoke `$improve-harness`.

```sh
mkdir -p ~/.codex/skills/improve-harness
cp -n harness/skills/improve-harness/codex/SKILL.md ~/.codex/skills/improve-harness/
```

The GLM bridge is optional:

```bash optional
cp -R harness/skills/glm-bridge ~/.claude/skills/
```

The reminder is optional. Copy the hook, then add the entries to `~/.claude/settings.json`:

```bash optional
mkdir -p ~/.claude/hooks
cp harness/hooks/improve-nudge.py harness/hooks/improve_cmd_parse.py harness/hooks/shared_file.py ~/.claude/hooks/
```

```json optional
{
  "hooks": {
    "SessionStart": [
      {"matcher": "startup", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/improve-nudge.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" session-start", "timeout": 10}]}
    ],
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/improve-nudge.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" prompt", "timeout": 10}]}
    ],
    "PostToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/improve-nudge.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\" finished", "timeout": 10}]}
    ]
  }
}
```

</details>

## Check it works

Type `/wait-what` after any answer. You get a short plain version and no tool runs.
In a repo with no pull request, `/pr status` prints `No PR for current branch`.
For the reminder, run `python3 -m pytest harness/hooks/test_improve_nudge.py`.

## Remove

```bash
rm ~/.claude/commands/{review,research,wait-what,nextsession,pr}.md
rm -r ~/.claude/references/improve ~/.claude/skills/improve
rm ~/.claude/scripts/improve_{ask_classes,ask_picks,digest,ledger}.py
rm ~/.claude/scripts/improve_{evidence,focus,focus_evidence}.py
rm ~/.claude/scripts/_improve_evidence_store.py ~/.claude/scripts/session_scan.py \
    ~/.claude/scripts/tool_error_clusters.py
rm -f ~/.claude/hooks/improve-nudge.py ~/.claude/hooks/improve_cmd_parse.py   # if installed
```

Keep the merge helpers, and the files under `skills/plan-execute` and `skills/mods`, if other modules use them.
Remove the GLM bridge and the Codex copy only if you installed them here.

`./install-module --remove general-commands` also takes the reminder's three entries out of `settings.json`.

## Archived

`/parallel` and `/user-testing` are archived. This repo does not include them, because the subagents they call no longer exist.

## Files

- `harness/commands/{review,research,wait-what,nextsession,pr}.md`: the commands
- `harness/skills/improve/`, `harness/references/improve/`: `/improve`
- `harness/skills/glm-bridge/`: `/glm-bridge` (optional)
- `harness/scripts/`: helpers for `/improve`, and the merge helper `merge_when_green.py`
- `harness/hooks/improve-nudge.py`: a reminder to run `/improve` (optional)

`/improve` uses `session_scan.py` to list the failed, slowest and largest tool calls of the session.
It needs this because after a compaction Claude sees only the end of a long session.

### The `/improve` reminder (optional)

At session start, the hook offers `/improve full` when the last full run is more than 30 days old.
When you correct Claude, or a session pushes, merges or deploys, it writes a small signal file and prints nothing.
`harness/scripts/improve_focus.py` only counts these signals until you run `improve_evidence.py activate`.
After that it can start a short check of the current task.
State goes to `~/.gearbox-state/improve/`.
To turn it off, set `IMPROVE_NUDGE=off` or create the file `~/.gearbox-state/improve/DISABLED`.
