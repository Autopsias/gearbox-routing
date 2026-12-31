# Gearbox documentation

Gearbox is the engineering system around your coding agents. It turns an idea into a plan, gives each
session the right model, and counts work as done only when it passes your checks. It works in Claude
Code, Codex, Antigravity and other agents. These pages show how to use it.

## Start here

1. **[Get started](GETTING-STARTED.md)**: find the traps in a piece of your code, then give each kind of
   task its own model. 10 minutes, in your agent.
2. **[Your first plan](FIRST-PLAN.md)**: one job from start to finish. A failed test sends the
   work back.

## Install and use it

| Page | Use it to |
|---|---|
| [Modules](MODULES.md) | Choose modules |
| [Catalogue](CATALOG.md) | Find one skill, command or hook |
| [Install](INSTALL.md) | Install, update or remove |
| [Providers and agents](PROVIDERS.md) | See what works in your agent, and choose the company of your models |
| [Modules in your agent](MODULES.md#use-a-module-in-another-agent) | Use a module in Codex, Antigravity, Cursor and others |
| [Integration](INTEGRATION.md) | Connect your own tool, agent or CI |
| [Troubleshooting](TROUBLESHOOTING.md) | Repair a problem |

## Understand

| Page | It explains |
|---|---|
| [How plans work](PLAN-FRAMEWORK.md) | Sessions, checks, where a plan stops for you |
| [How routing works](../ARCHITECTURE.md) | The policy file, line by line |
| [How to tune the routing](METHODOLOGY.md) | How to choose a model and an effort from evidence |
| [What each part sends, and where](PRIVACY.md) | Which modules send your work to another company |

## Words we use

| Word | Meaning |
|---|---|
| **Agent** | The program that you talk to: Claude Code, Codex, Antigravity, Cursor or another one |
| **Subagent** | A second agent that your agent starts for one task. It has its own context |
| **Skill** | Instructions that the agent loads when a task needs them. You can also type `/name` |
| **Command** | Instructions that start only when you type `/name` |
| **Hook** | A small program that Claude Code runs at a fixed moment, for example before each shell command |
| **Module** | One or more skills, commands, subagents or hooks with all their files, and a card that explains them |
| **Plan** | A large job, split into sessions, in a folder in your repo |
| **Session** | In a plan: one step, done by one subagent. Outside a plan: one open conversation with your agent |
| **Check** | A test or a review that a session must pass. The files call it a *gate* |
| **Harden** | Look for what is wrong with a plan before you run it |
| **Task class** | How hard a task is, in five steps from `mechanical` to `linchpin` |
| **Effort** | How much work a model puts into an answer. [Each company has its own setting](PROVIDERS.md#effort-is-not-the-same-everywhere) |
| **Routing policy** | The file that says which class gets which model and effort |
| **Worktree** | A second folder of the same git repo, on its own branch |
| **Orca** | [An open-source app](https://github.com/stablyai/orca) that runs many agents in tabs. Optional: [what it adds](modules/run-board.md#with-orca) |

## About the project

[Contributing](../CONTRIBUTING.md) · [Versions](VERSIONING.md) · [Changelog](../CHANGELOG.md) ·
[Where the modules come from](HARNESS.md) · [How private data stays out](../GENERICIZATION.md) ·
[Security](../SECURITY.md)
