# Get started

In about 10 minutes you have a guard for your git work, a status line, and a model for
each kind of task. You can undo each step.

You need [Claude Code](https://code.claude.com/docs), `git`, `bash`, `jq` and Python 3.
For Codex or Antigravity, start at [step 4](#4-give-each-task-its-own-model).

## 1. Get Gearbox

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing
```

Keep this folder. You install, update and remove parts from here.

## 2. Look, then install two small parts

`--dry-run` shows each step and changes nothing:

```console
$ ./install-module --dry-run git-safety
== git-safety
  would run:
    mkdir -p ~/.claude/hooks ~/.claude/rules
    cp harness/hooks/git-tree-guard.py ~/.claude/hooks/
    cp harness/rules/git-safety.md ~/.claude/rules/
  settings.json: added a PreToolUse hook (dry run)
```

Now install it, together with the status line:

```bash
./install-module git-safety statusline
```

The installer copies files into `~/.claude` and adds the hook to
`~/.claude/settings.json`. It keeps your own settings and saves a copy of the file first.
If you already have a status line, this one replaces it.

## 3. See them work

Start a **new** Claude Code session. Claude Code reads new parts only at the start.

**The status line** shows your limits, how full the context is, and the prompt cache:

```text
5h:12% (2h26m) 7d:31% (6d7h) | Ctx:18% | Cache:94% warm
```

**The guard** acts when Claude tries to throw away your work. In a repo with an uncommitted
change, ask Claude to run `git reset --hard`:

```text
BLOCKED: `git reset --hard` would discard 1 tracked modification(s) in ~/code/acorn-shop.

At risk:
   M README.md

Do one of these instead:
  1. Scope it to your own paths:   git checkout -- <the paths you changed>
  2. Undo one operation properly:  git revert --abort  /  git merge --abort
  3. Keep the work first:          git switch -c wip/<name> && git commit -am wip
  4. Genuinely intend the discard: re-run with GEARBOX_ALLOW_DIRTY_RESET=1
```

## 4. Give each task its own model

This part is the routing policy: one file that says which model and which effort each kind
of task gets. Try it in an empty folder first. Your real setup does not change:

```bash
./install.sh --accept-example-profile
```

The last lines must say `guard: PASS`. `--accept-example-profile` says that you know this:
the model names and prices are dated examples, and you can change them.

Then install it for real:

```bash
# Claude Code
./install.sh --platform claude --target-home "$HOME/.claude" \
  --i-understand-this-mutates-live-home --accept-example-profile

# OpenAI Codex
./install.sh --platform codex --target-home "$HOME/.codex" \
  --i-understand-this-mutates-live-home --accept-example-profile

# Google Antigravity
./install.sh --platform antigravity --target-home "$HOME/.gemini/config" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**What changed.** Your `CLAUDE.md` (or `AGENTS.md`) keeps its text and gets one new block:

| Class | Cues | Resolved tier |
|---|---|---|
| mechanical | rename/format · codemod · doc edit | claude-haiku-5-5 · low |
| standard_build | CRUD · wiring · templated feature · scaffold | claude-sonnet-5-6 · medium |
| agentic_build | multi-file · integration · non-obvious debug | claude-sonnet-5-6 · high |
| deep_reasoning | architecture · security · ambiguous · hard root-cause | claude-opus-5-6 · high |
| linchpin | one-shot irreversible · plan-foundational call | claude-opus-5-6 · high |

**What you see.** When the agent gives work to a subagent, it names the kind of work and
picks the model from this table. It cannot change the model of your own session. When that
model does not fit the task, it tells you to use `/model` or `/effort`.

[How routing works](../ARCHITECTURE.md) · [Other providers](PROVIDERS.md) ·
[Every flag of the installer](INSTALL.md)

## 5. Choose what comes next

| You want to… | Do this |
|---|---|
| Give an agent a job that is too large for one chat | [Your first plan](FIRST-PLAN.md) |
| Get a second opinion on a change | [`./install-module adversarial-review`](modules/adversarial-review.md) |
| Know how healthy a repo is | [`./install-module repo-health`](modules/repo-health.md) |
| See what your sessions cost | [`./install-module cost-and-usage`](modules/cost-and-usage.md) |
| Look at everything | [All modules](MODULES.md) or `./install-module --list` |

Install only what you use. Claude Code adds the name and the description of each skill,
command and subagent to every session.

## Undo it

```bash
./install-module --remove git-safety      # takes its hook out of settings.json
./install-module --remove statusline
```

Each command also prints the `rm` lines for the files, so that you decide what goes.

To remove the routing policy:

```bash
./install.sh --target-home "$HOME/.claude" --i-understand-this-mutates-live-home --uninstall
```

It restores the files that it changed. [The details](INSTALL.md#remove).

Something did not work? [Troubleshooting](TROUBLESHOOTING.md).
