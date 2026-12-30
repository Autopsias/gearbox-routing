# General commands

Small slash commands. Install only the rows you want.

| | |
|---|---|
| **Status** | Optional · see the table |
| **Platform** | Any |
| **Needs** | See the table |

## The commands

| Command | What it does | Needs | Cautions |
|---|---|---|---|
| `/improve` | Reviews a session for changes to instructions or skills. | Python 3 and the references below. | Review each proposed edit before you approve it. |
| `/glm-bridge` | Asks Claude for a second opinion from a GLM session. | A separate Claude login and a compatible Claude CLI. | The prompt goes to Claude and uses your plan. |
| `/review` | Sends `--deep` to `/adversarial-review`, and everything else to Claude Code's built-in `/code-review`. | [Adversarial review](adversarial-review.md) for `--deep`. | Only you can start it. |
| `/research <topic>` | Marks the session as research, so that automatic compaction waits much longer. | The [compaction policy](compaction.md) hook. Without it the command changes nothing. | A large context costs more on each turn. |
| `/wait-what` | Asks Claude to explain its last reply again in plain words. Uses no tools. | Nothing | — |
| `/nextsession [focus]` | Writes a self-contained prompt to continue the work in a new session. | Nothing | — |
| `/pr [status\|sync\|create\|merge]` | `/pr` alone stages, commits and pushes. Other forms show the PR status, merge the base branch in, or create and merge a pull request. | `git`, `gh` (signed in), `jq` and Python 3.11 or later. | **`/pr` alone runs `git add -A`, commits and pushes without asking.** |

## Install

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

For Codex, install the Claude files above first. Then copy the Codex version only if its destination is free.
Start a new session and invoke `$improve-harness`.

```sh
mkdir -p ~/.codex/skills/improve-harness
cp -n harness/skills/improve-harness/codex/SKILL.md ~/.codex/skills/improve-harness/
```

The GLM bridge is optional. Review which files the prompt can refer to before you send it.

```bash optional
cp -R harness/skills/glm-bridge ~/.claude/skills/
```

`session_scan.py` lists the failed, slowest and largest tool calls of the current
session. `/improve` runs it, because after a compaction Claude sees only the end
of a long session.

Optional: the `/improve` nudge. `harness/hooks/improve-nudge.py` offers
`/improve full` at session start when the last full run is more than 30 days
old. When you correct Claude, and when a session pushes, merges or deploys, the
hook writes one small signal file and prints nothing.
`harness/scripts/improve_focus.py` reads those signals at the close of a task. It
only counts them until you run `improve_evidence.py activate` yourself; after
that it can start a short check of the current task. State goes to
`~/.gearbox-state/improve/`. Set `IMPROVE_NUDGE=off`, or make the file
`~/.gearbox-state/improve/DISABLED`, to turn it off.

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

`./install-module general-commands --with-optional` adds the GLM bridge, the nudge and its three hook entries. The Codex copy stays a separate step.

## Check it works

Type `/wait-what` after any answer: you get a short plain-language version and
no tool runs. In a repo with no pull request, `/pr status` prints
`No PR for current branch`. For the nudge: `python3 -m pytest harness/hooks/test_improve_nudge.py`.

## Remove

```bash
rm ~/.claude/commands/{review,research,wait-what,nextsession,pr}.md
rm -r ~/.claude/references/improve ~/.claude/skills/improve
rm ~/.claude/scripts/improve_{ask_classes,ask_picks,digest,ledger,evidence,focus,focus_evidence}.py
rm ~/.claude/scripts/_improve_evidence_store.py ~/.claude/scripts/session_scan.py ~/.claude/scripts/tool_error_clusters.py
rm -f ~/.claude/hooks/improve-nudge.py ~/.claude/hooks/improve_cmd_parse.py   # if installed
```

Keep the merge helpers, and the files under `skills/plan-execute` and `skills/mods`, if other modules use them. Remove the optional GLM and Codex skills only if you installed them here.

`./install-module --remove general-commands` also takes the nudge's three
entries out of `settings.json`.
