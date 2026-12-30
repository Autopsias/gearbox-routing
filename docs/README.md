# Documentation

**New here?** Read [Get started](GETTING-STARTED.md), then [Your first plan](FIRST-PLAN.md).

## Learn

| Page | You get |
|---|---|
| [Get started](GETTING-STARTED.md) | Two small parts and the model routing, in 10 minutes |
| [Your first plan](FIRST-PLAN.md) | A real job from start to finish, with a check that refuses "done" |

## Do

| I want to… | Page |
|---|---|
| Choose modules | [Modules](MODULES.md) |
| Find one skill, command or hook | [Catalogue](CATALOG.md) |
| Install, update or remove | [Install](INSTALL.md) |
| Use OpenAI, Gemini or Z.ai models | [Providers](PROVIDERS.md) |
| Use a module in Codex | [Modules in Codex](MODULES.md#use-a-module-in-codex) |
| Connect my own tool, agent or CI | [Integration](INTEGRATION.md) |
| Repair a problem | [Troubleshooting](TROUBLESHOOTING.md) |

## Understand

| Page | It explains |
|---|---|
| [How plans work](PLAN-FRAMEWORK.md) | Sessions, checks, where a plan stops for you |
| [How routing works](../ARCHITECTURE.md) | The policy file, line by line |
| [How to tune the routing](METHODOLOGY.md) | How to choose a model and an effort from evidence |
| [What each part sends, and where](PRIVACY.md) | Which modules send your work to another company |

## Contribute

[Contributing](../CONTRIBUTING.md) · [Versions](VERSIONING.md) · [Changelog](../CHANGELOG.md) ·
[Where the modules come from](HARNESS.md) · [How private data stays out](../GENERICIZATION.md) ·
[Security](../SECURITY.md)

## Words we use

| Word | Meaning |
|---|---|
| **Agent** | The program that you talk to: Claude Code, Codex or Antigravity |
| **Subagent** | A second agent that your agent starts for one task. It has its own context |
| **Skill** | Instructions that the agent loads when a task needs them. You can also type `/name` |
| **Command** | Instructions that start only when you type `/name` |
| **Hook** | A small program that Claude Code runs at a fixed moment, for example before each shell command |
| **Module** | One or more of these with all their files, and a card that explains them |
| **Plan** | A large job, split into sessions, in a folder in your repo |
| **Session** | One step of a plan, done by one subagent. Also: one run of Claude Code |
| **Check** | A test or a review that a session must pass. The files call it a *gate* |
| **Harden** | Look for what is wrong with a plan before you run it |
| **Task class** | How hard a task is, in five steps from `mechanical` to `linchpin` |
| **Effort** | How long a model thinks before it answers |
| **Routing policy** | The file that says which class gets which model and effort |
| **Worktree** | A second folder of the same git repo, on its own branch |
| **Orca** | [A desktop app](https://github.com/stablyai/orca) that runs many agents in tabs. Optional |
