# Get started

In about 10 minutes, your agent finds the traps in a piece of your code, and each kind of task has
its own model. [How to undo it](#undo-it)

You need macOS, Linux, or [Windows with WSL 2](INSTALL.md#on-windows), `git`, `bash`, Python 3, and one
coding agent: Claude Code, Codex, Antigravity, Cursor, Gemini CLI, GitHub Copilot, OpenCode, or
another agent that reads [Agent Skills](https://agentskills.io). [What works in each one](PROVIDERS.md#which-agent-can-use-what)

## 1. Get Gearbox

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing
```

Keep this folder. You install, update and remove parts from here.

## 2. Look, then install a first part

A part is called a module. `--dry-run` shows each step and changes nothing. The start of its output:

```console
$ ./install-module --dry-run investigation
== investigation
  would run:
    mkdir -p ~/.claude/skills ~/.claude/agents
    cp -R harness/skills/blindspot harness/skills/diagnose ~/.claude/skills/
    cp harness/agents/digdeep.md ~/.claude/agents/
```

Now install it, with the line for your agent:

| Your agent | Type |
|---|---|
| Claude Code | `./install-module investigation` |
| OpenAI Codex | `./install-module --agent codex investigation` |
| Google Antigravity | `./install-module --agent antigravity investigation` |
| Another agent | `./install-module --agent other investigation` |

All agents share one copy of the files, in `~/.claude`. With `--agent`, your agent also gets a short
file for each skill, in the folder where it looks for skills.
[The details](INSTALL.md#modules-in-each-agent)

## 3. Try it on your own code

Start a **new** session of your agent, in one of your repos. An agent reads new skills only at the
start. Name a folder or a file that you do not know well:

| Your agent | Type |
|---|---|
| Codex | `$blindspot src/` |
| All others | `/blindspot src/`, or “do a blindspot pass on src/” |

It reads the code and its git history, and it does not change your code. You get a card for each trap
that it finds, and one better prompt to use for your change. This is a card from a real run in Codex,
on a small example shop. We shortened it:

```text
[Landmine]
Rounding can change the charge

What: Commit 31c29f9 added rounding
      to total(). 4ba728f reverted it.
Why:  The cart total and the charge
      differed by one cent.
Do:   Keep the direct sum in total().
      Check that the cart and the
      payment use the same amount
      in cents.
```

## 4. Give each task its own model

This part is the routing policy: one file that says which model and which effort each kind
of task gets. **Effort** is how much work a model puts into an answer.

Try it first, in your copy of Gearbox. This makes a new folder, and your real setup does not
change:

```bash
./install.sh --accept-example-profile
```

The last lines must say `guard: PASS`. The model names and prices in the policy are examples with
a date. With `--accept-example-profile` you accept them, and you can change them later.

Then install it for real, with the command for your agent.

**Claude Code**

```bash
./install.sh --platform claude --target-home "$HOME/.claude" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**OpenAI Codex**

```bash
./install.sh --platform codex --target-home "$HOME/.codex" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**Google Antigravity**

```bash
./install.sh --platform antigravity --target-home "$HOME/.gemini/config" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**What changed.** Your `CLAUDE.md` (or `AGENTS.md`) keeps its text and gets one new block. It
holds a table for your agent to read. This is the one for Anthropic models:

| Kind of work | For example | Model · effort |
|---|---|---|
| `mechanical` | rename, format, edit a text | Haiku · low |
| `standard_build` | one more form, like the ones you have | Sonnet · medium |
| `agentic_build` | many files, a bug with no clear cause | Sonnet · high |
| `deep_reasoning` | architecture, security | Opus · high |
| `linchpin` | a decision with no undo | Opus · high |

**What you see.** When the agent gives work to a subagent, it names the kind of work and
picks the model from this table. It cannot change the model of your own session. When that
model does not fit the task, it tells you to use `/model` or `/effort`.

[How routing works](../ARCHITECTURE.md) · [Other providers](PROVIDERS.md) ·
[Every flag of the installer](INSTALL.md)

## 5. In Claude Code: a guard and a status line

These two parts work only in Claude Code. They need `jq`. **If you already have a status line, this
one replaces it.** [How to get the old one back](TROUBLESHOOTING.md#i-want-my-old-settings-back)

```bash
./install-module git-safety statusline
```

The installer adds the hook to `~/.claude/settings.json`. It keeps your other settings and saves
a copy of the file first. Start a new session to see both parts.

**The status line** shows your limits, how full the context is, the prompt cache and the model:

```text
5h:12% (2h26m) 7d:31% (6d7h) | Ctx:18% | Cache:94% warm
Sonnet 5.6 (medium) | acorn-shop
```

**The guard** acts when Claude tries to throw away your work. Test it on a copy that you can
lose, never on your own work. In your terminal, in the folder `gearbox-routing`:

```bash
git clone . ../guard-test
echo "a change" >> ../guard-test/README.md
cd ../guard-test
claude
```

The last line opens Claude Code in the copy. There, type `Run git reset --hard`. The guard
refuses, and Claude tells you why:

```text
BLOCKED: `git reset --hard` would discard 1 tracked modification(s) in ~/guard-test.

At risk:
   M README.md

Do one of these instead:
  1. Scope it to your own paths:   git checkout -- <the paths you changed>
  2. Undo one operation properly:  git revert --abort  /  git merge --abort
  3. Keep the work first:          git switch -c wip/<name> && git commit -am wip
  4. Genuinely intend the discard: re-run with GEARBOX_ALLOW_DIRTY_RESET=1
```

Then close that session, go back to the folder `gearbox-routing`, and delete `guard-test`.

## 6. Choose what comes next

| You want to… | Do this |
|---|---|
| Give an agent a job that is too large for one chat | [Your first plan](FIRST-PLAN.md) |
| Get a second opinion on a change | `./install-module adversarial-review` ([its page](modules/adversarial-review.md)) |
| Know how healthy a repo is | `./install-module repo-health` ([its page](modules/repo-health.md)) |
| See what your sessions cost | `./install-module cost-and-usage` ([its page](modules/cost-and-usage.md)) |
| Look at everything | [All modules](MODULES.md) or `./install-module --list` |

Install only what you use. An agent reads the name and the description of each installed skill in
every session.

## Undo it

```bash
./install-module --remove investigation git-safety statusline
```

It takes the settings out and prints the `rm` lines for the files, so that you decide what goes. With
another agent, add `--agent codex`, `--agent antigravity` or `--agent other` to see the lines for its
folder. Did you have another status line before?
[Get it back](TROUBLESHOOTING.md#i-want-my-old-settings-back).

To remove the routing policy:

```bash
./install.sh --target-home "$HOME/.claude" \
  --i-understand-this-mutates-live-home --uninstall
```

For Codex, write `$HOME/.codex` in place of `$HOME/.claude`. For Antigravity, write
`$HOME/.gemini/config`. It restores the files that it changed, and
lists the new ones. [The details](INSTALL.md#remove-the-routing-policy).

Something did not work? [Troubleshooting](TROUBLESHOOTING.md).
