# Plan pipeline (`/plan-builder`, `/plan-execute`, `/plan-harden`)

Turns a large job into a plan of sessions, then runs them through subagents and checks each
result. A run uses many tokens. Some checks send your diff to another vendor. With your
permission, it pushes to your default branch.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module plan-pipeline
```

| | |
|---|---|
| **Status** | Stable — large, and has its own tests |
| **Platform** | Any with `python3` and `git`. The scripts use the standard library only. |
| **Needs** | Claude Code, [Codex or Antigravity](../FIRST-PLAN.md#in-codex-or-antigravity). Optional: the Codex CLI and `gitleaks` (without them, each `llm-review-*` gate waits for you), research MCP servers (prior-art search), [adversarial review](adversarial-review.md) and [grilling](grilling.md) for `/plan-harden`. |

## Use it

Ask your agent to "build a plan for <your job>". `/plan-builder` interviews you and writes a
folder, `_plans/<slug>-<date>/`, in your project. Its `PLAN.html` page shows each session and
its state. Then run the plan.

| You say | What happens |
|---|---|
| `/plan-builder` | Builds the plan, which takes about 10 minutes. Then it starts `/plan-harden`, if you installed it. `--no-harden` skips that. |
| `/plan-harden _plans/<folder>` | Tests the plan before you run it: research, questions to you, a two-model review and a premortem. It takes 30 to 80 minutes. |
| `/plan-execute _plans/<folder>` | Runs all sessions. It stops at each question in the plan and at blockers. It asks for your approval before it publishes. |
| `/plan-execute _plans/<folder> --auto` | Also gives the permission to publish. It merges by itself when every check passes. |
| `/plan-execute _plans/<folder> --status` | Shows the state of the plan. |

To publish means to push, to open a pull request or to merge. A question in the plan stops
both forms of the run. With `--auto --no-auto-land`, the merge stays with you. A plan that
declares its own push step pushes without a further question.

`/plan-harden` is part of the optional install, and it uses two more modules. Without it, type
`/plan-builder --no-harden`.

```bash
./install-module --with-optional plan-pipeline
./install-module grilling adversarial-review
```

Two guides explain the rest: [your first plan](../FIRST-PLAN.md), step by step, and
[how plans work](../PLAN-FRAMEWORK.md), with a diagram.

## When a run stops

- **A question or a checkpoint.** You get the decision to make. Answer in the chat. Your agent
  saves your words in `<plan folder>/_decisions/` and goes on.
- **A halted session.** Your answer goes to the next attempt of that session. After repeated
  halts, the tool asks for a cost report. After the third review halt, you accept the open
  findings, split the session or escalate. One more review round is not an option.
- **The merge.** `land` merges your default branch into the plan and runs the checks on the
  result. Without `--auto`, it waits for your approval (`land-ack`). `finish` then pushes the
  plan record and reads CI.
- **Uncommitted files.** Commit or discard the files that the run lists as `left_uncommitted`
  before `land`.

The full rules are in `harness/skills/plan-execute/SKILL.md`.

## Cautions

- **It writes to your git repo.** It writes `_plans/` into the project and can make `plan/*`
  branches and worktrees. `land` pushes to your default branch after your approval or with
  `--auto`.
- **It uses many tokens.** It dispatches many subagents, above all with `--auto`.
- **The `llm-review-*` gates send your diff to another vendor.** Work that Claude wrote goes
  to the Codex CLI. The lists are in `executor_policy.verification` of the routing policy.
  Without that block, without Codex or without `gitleaks`, each of these gates waits for a
  person.
- **These gates do not know your clients.** They refuse a project with a secret or a `.env`
  file, and nothing else. When a client's code must stay with one vendor, do not put an
  `llm-review-*` gate in the plan.
- **The default gate `code-review-gate` fails on purpose.** Use the `llm-review-*` gates, or
  define your own in `<project>/.claude/eval-gates.json`.
- **Do not name the `eval-smoke-baseline` gate in a plan** unless your project has its own
  `eval` skill. This repo does not ship one.
- **It can accept small review findings without you.** This happens only after the last repair
  round, when the tests pass. With the [follow-up ledger](follow-ups.md), it also books a later
  check. Without that module, it stops and asks you, except with `--auto`. The report names
  each open finding. `--interactive` turns this off.
- **A step that names the `council` skill is skipped until you turn it on.**
  [Council](council.md) needs its module and `council_auto_policy` with `enabled: true` in
  `model-routing.yaml`.
- **It refuses a folder that iCloud, Dropbox or a network drive syncs**, unless you pass
  `--unsafe-lock`.
- **A retired Codex model is refused.** A session pinned to `gpt-5.6-sol` or `gpt-5.5` stops
  and names the fix, `amend-session` with a model that your Codex plan offers.
- **Keep one routing policy current.** This module reads `~/.claude/model-routing.yaml`.
  `install.sh` writes a second one to `~/.claude/claude/`. To refresh this one, copy
  `harness/model-routing.yaml`, not `claude/model-routing.yaml`, or escalation stops working.
- **The `Stop` entry holds two hooks**, `turnend-guard.py` and `agent-elapsed-nag.py`.
  `./install-module --remove` for either of their modules removes the whole entry. A hook
  whose file is missing skips itself.
- **`tier-opus-max`, `tier-sonnet-low` and `tier-sonnet-max` are for a GLM / Z.ai setup.**

## Install

`./install-module plan-pipeline` does the required steps for you. With `--with-optional`, it
also copies the add-ons and adds the guard hooks to `~/.claude/settings.json`.

<details>
<summary>Install by hand</summary>

The paths are fixed: `plan-execute` finds its agents, scripts and policy by going up three
folders from its own location.

```bash
mkdir -p ~/.claude/skills ~/.claude/agents ~/.claude/scripts ~/.claude/references
cp -R harness/skills/plan-builder harness/skills/plan-execute ~/.claude/skills/
cp harness/agents/tier-*.md harness/agents/session-effort-worker.md ~/.claude/agents/
cp harness/scripts/resolve_route.py harness/scripts/resolve_route_demo.py harness/scripts/model_prices.py \
   harness/scripts/session_senders.py harness/scripts/worktree_archive.py harness/scripts/worktree_facts.py \
   harness/scripts/orca_path.py ~/.claude/scripts/
cp harness/scripts/merge_when_green.py harness/scripts/_merge_*.py harness/scripts/_workflow_yaml.py harness/scripts/harvest_hold.py \
   harness/scripts/verified_trailer.py harness/scripts/commit_verification_count.py ~/.claude/scripts/
cp harness/scripts/codex_supervised.py harness/scripts/codex_watchdog.py ~/.claude/scripts/
cp -R harness/scripts/plan_board ~/.claude/scripts/
cp harness/references/prototyping.md harness/references/plan-clients.md ~/.claude/references/
cp -n harness/model-routing.yaml ~/.claude/model-routing.yaml    # -n: never replace your own
```

Optional add-ons:

```bash optional
# Plan helpers and /plan-harden
mkdir -p ~/.claude/commands
cp harness/scripts/repo-profile-cache.py ~/.claude/scripts/
cp -R harness/references/shared harness/references/plan-harden ~/.claude/references/
cp harness/commands/plan-harden.md ~/.claude/commands/
cp -R harness/skills/plan-harden ~/.claude/skills/

# Guard hooks
mkdir -p ~/.claude/hooks
cp harness/hooks/shared_file.py harness/hooks/turnend-guard.py harness/hooks/verify-state-guard.py ~/.claude/hooks/
```

For the guard hooks, add each entry to the matching list under `"hooks"` in
`~/.claude/settings.json`, and keep your own entries.

```json optional
{
  "hooks": {
    "Stop": [
      {"hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/turnend-guard.py\"; [ -f \"$p\" ] || exit 0; exec python3 \"$p\"", "timeout": 10, "statusMessage": "Turn-end guard: open plan work?"}, {"type": "command", "command": "p=\"$HOME/.claude/hooks/agent-elapsed-nag.py\"; [ -f \"$p\" ] || exit 0; python3 \"$p\" stopbg", "timeout": 5}]}
    ],
    "PreToolUse": [
      {"matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/verify-state-guard.py\"; [ -f \"$p\" ] || exit 0; in=$(cat) || { echo \"verify-state-guard: the check itself failed (could not read the call) - refusing this call.\" >&2; exit 2; }; case \"$in\" in *'\"agent_id\"'*) ;; *) exit 0;; esac; m(){ local LC_ALL=C; case \"$in\" in *[!\\ -~]*|*_[vV][eE][rR][iI][fF][yY]_[sS][tT][aA][tT][eE]*|*'\\u'*) return 0;; esac; return 1; }; m || exit 0; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; printf '%s' \"$in\" | python3 \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; [ $s -eq 0 ] && exit 0; [ $s -eq 2 ] && exit 2; echo \"verify-state-guard: $p exited $s without a decision - refusing this call. Fix or remove $p.\" >&2; exit 2", "timeout": 30, "onFailure": "block"}]}
    ]
  }
}
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/plan-execute/scripts/run.py --help
```

It prints the list of subcommands. Then, in a git repo, ask your agent to "build a
plan for <a task>", and run `/plan-execute _plans/<folder> --status`.

## Remove

```bash
rm -r ~/.claude/skills/plan-builder ~/.claude/skills/plan-execute
rm ~/.claude/agents/tier-*.md ~/.claude/agents/session-effort-worker.md
rm ~/.claude/commands/plan-harden.md ~/.claude/hooks/turnend-guard.py \
    ~/.claude/hooks/verify-state-guard.py
```

Keep `~/.claude/model-routing.yaml`, `~/.claude/references/prototyping.md` and the scripts if
another module uses them.
Run `./install-module --remove plan-pipeline` to take the hook entries out of `settings.json`.
Plans that you built stay in each project's `_plans/` folder.

## Files

**Required** to build and run a plan:

- `harness/skills/plan-builder/`: the builder skill, its scripts and the dashboard template
- `harness/skills/plan-execute/`: the runner skill and `scripts/run.py`, the command-line tool that it calls
- `harness/agents/tier-*.md`, `harness/agents/session-effort-worker.md`: one small subagent for each model and effort pair
- `harness/model-routing.yaml`: the routing policy, read from `~/.claude/model-routing.yaml`
- `harness/scripts/resolve_route.py`, `harness/scripts/model_prices.py`: read the policy and the prices
- `harness/scripts/plan_board/`: warns before a session about changes on the main branch to the same files
- `harness/scripts/worktree_archive.py`, `harness/scripts/worktree_facts.py`, `harness/scripts/orca_path.py`: save the ignored files of a merged plan's worktree before its removal
- `harness/scripts/session_senders.py`: names what can send data out, before a session opens private data
- `harness/scripts/codex_supervised.py`, `harness/scripts/codex_watchdog.py`: run Codex for a review or a session, and restart it when its output stops
- `harness/references/prototyping.md`: how the builder tries a doubt as a small prototype before the draft

**Optional add-ons:**

- **Plan helpers** (`harness/scripts/repo-profile-cache.py`, `harness/references/shared/`, `harness/references/plan-harden/`): a cache of the repo profile, shared contracts and prompts
- `/plan-harden` (`harness/commands/plan-harden.md` and the plan helpers): the review of a plan before you run it
- **Guard hooks** (`harness/hooks/turnend-guard.py`, `harness/hooks/verify-state-guard.py`): Claude cannot end a turn while a session that it started is open. Subagents cannot write the review record.
- **Git hook** (`harness/githooks/pre-push`): only for a repo laid out like the harness, not for your project repo. A push waits at most 300 s while `land` pushes.

`turnend-guard.py` also refuses a reply that says `Needs you: nothing` beside work that it
names as open. `harness/skills/plan-harden/` holds only the Codex CLI version of
`/plan-harden`. The Claude Code version is the command file.
