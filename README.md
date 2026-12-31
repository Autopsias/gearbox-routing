<h1 align="center">Gearbox</h1>

<p align="center">
  <strong>Run many AI coding agents. Trust what they deliver.</strong>
</p>

<p align="center">
  <a href="https://github.com/Autopsias/gearbox-routing/actions/workflows/verify.yml"><img alt="Checks" src="https://img.shields.io/github/actions/workflow/status/Autopsias/gearbox-routing/verify.yml?label=checks"></a>
  <a href="https://agentskills.io"><img alt="Agent Skills: open standard" src="https://img.shields.io/badge/Agent_Skills-open_standard-555"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-555"></a>
</p>

Gearbox is the engineering system around your coding agents. It turns an idea into a
specification, a plan and parallel sessions. Each session gets the right model. Its work
counts as done only when your tests and reviews pass.

Use the agent that you have: **Claude Code, Codex, Antigravity**, or
[another one](#works-with-your-agent-and-your-models). Use models from **Anthropic, OpenAI,
Google or Z.ai**. When you change one, your plans, your rules and your checks stay.

<p align="center">
  <a href="#start">Start</a> ·
  <a href="#what-you-can-do-with-it">What you can do</a> ·
  <a href="#works-with-your-agent-and-your-models">Works with</a> ·
  <a href="#see-it-work">See it work</a> ·
  <a href="docs/README.md">Docs</a>
</p>

<p align="center">
  <a href="docs/modules/run-board.md#your-plans-as-a-building"><picture>
    <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="docs/assets/project-building-small-dark.svg">
    <source media="(max-width: 500px)" srcset="docs/assets/project-building-small-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/project-building-dark.svg">
    <img alt="An example web shop, drawn as a building with four floors: catalogue and cart, checkout and payment, returns, other countries. The two lower floors hold green blocks. One tall red block stands on the second floor, and a line goes up from it to the words: no later check. The blocks of the two upper floors are only outlines." src="docs/assets/project-building-light.svg" width="840">
  </picture></a>
</p>

<p align="center">
  An example shop, drawn as a building by Gearbox. Each floor is a plan, each block a requirement.<br>
  Green: the check passed. Tall block: the last check of a payment rule failed, and no later plan checks it.<br>
  Flat mark: failed first, passed later. Outline: not checked yet.
</p>

## Why Gearbox

One agent in one chat is easy to check. Ten agents in five projects are not.

| Agents alone | Agents with Gearbox |
|---|---|
| The agent says “done”. You find the fault later | Tests and reviews decide what is done. A failure goes back to the agent, with the reason |
| One strong model does everything, also the small edits | Each task gets the model and the effort that it needs. Repeated failure raises them |
| A large job gets lost in one long chat | A plan splits it into sessions with a clean context. Independent sessions run at the same time |
| Each agent has its own prompts and its own rules | One set of skills, one policy and one plan format for all your agents |
| You look through your tabs to see who waits for you | One page shows each question, each plan and each test run |
| The same mistake comes back next week | Gearbox reads your past sessions and proposes the rule or the check that stops it |

## What you can do with it

**Take an idea to merged code.** Start at any step:

| Step | Type | What you get |
|---|---|---|
| Specify | `/spec-builder` | A vision, a brief or requirements, written from your answers |
| Plan | `/plan-builder` | Sessions, with their order, their files and their checks |
| Challenge | `/plan-harden` | Two models look for faults in the plan, before any code exists |
| Build | `/plan-execute` | Sessions that run at the same time. Failed work goes back |
| Merge | | You approve. With `--auto`, green tests and a green CI are enough |

This line installs all of it, in the folder that you get in [Start](#start). For Codex or
Antigravity, add `--agent codex` or `--agent antigravity`:

```bash
./install-module --with-optional \
  spec-builder plan-pipeline \
  grilling adversarial-review
```

**Or take one part.** Each part is a module. Install it with `./install-module <name>`, then type
its command:

| You want | Install → then type |
|---|---|
| The right model for each task | `./install.sh`, as in [Get started](docs/GETTING-STARTED.md) |
| Many projects at the same time, with one list of questions for you | `plan-pipeline` `govrun` `follow-ups` `run-board` → [`/coordinate`](docs/modules/run-board.md#install) |
| To know the traps in old code before you touch it | `investigation` → `/blindspot <folder>` |
| A repo with a health score, and proof of what you can delete | `repo-health` `code-quality` → `/repo-health`, `/declutter` |
| A CI that is green, and then fast | `support-agents` `test-and-ci` → `/ci-orchestrate`, `/ci-speed` |
| A review or a decision by models of two or three companies | `adversarial-review` `council` → `/adversarial-review`, `/council` |
| A board document, checked against its sources | `trust-layer` → `/trust-run` |
| A long report as a short brief, in Claude Code | `eli5` `tldr` → `/tldr <file>` |
| Agents that learn from what went wrong | `general-commands` `routing-skills` → `/improve`, `/routing-retro` |
| Guards for your git work and a status line, in Claude Code | `git-safety` `statusline` → they work by themselves |

[More than 40 modules →](docs/MODULES.md) · [Every skill, command and hook →](docs/CATALOG.md)

## Start

You need macOS, Linux, or Windows with WSL 2, `git`, `bash`, Python 3, and one coding agent.
[The first steps on Windows](docs/INSTALL.md#on-windows)

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing
```

Install a first module, with the line for your agent:

| Your agent | Type |
|---|---|
| Claude Code | `./install-module investigation` |
| OpenAI Codex | `./install-module --agent codex investigation` |
| Google Antigravity | `./install-module --agent antigravity investigation` |
| Cursor, Gemini CLI, GitHub Copilot, OpenCode | `./install-module --agent other investigation` |

Open a new session of your agent in one of your repos. Point it at code that you do not know well.
In Codex, type `$` in place of `/`:

```text
/blindspot src/
```

It reads the code and its git history, and it does not change your code. It tells you what can go
wrong before you edit a line. This is a real answer, from Codex, for a small example shop. We
shortened it:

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

Then take one of these steps:

- **[Get started](docs/GETTING-STARTED.md)**: give each kind of task its own model. 10 minutes.
- **[Run your first plan](docs/FIRST-PLAN.md)**: a job that is too large for one chat.

## Works with your agent and your models

Every agent gets the same skills and the same plans. A plan that you start in one agent can go on in
another one.

| Your agent | Skills | Plans | Model choice | Guards |
|---|---|---|---|---|
| Claude Code | Yes | Yes | Yes | Yes |
| OpenAI Codex | Yes | [Yes](docs/FIRST-PLAN.md#in-codex-or-antigravity) | Yes | Not yet |
| Google Antigravity | Yes | [Yes](docs/FIRST-PLAN.md#in-codex-or-antigravity) | Yes | Not yet |
| Cursor, Gemini CLI, GitHub Copilot, OpenCode | Yes | Not tested | [By script](docs/INTEGRATION.md) | No |
| Your CI or your own tool | | | [By script](docs/INTEGRATION.md) | |

We run Gearbox in the first three. The agents in the fourth row load the skills through
[Agent Skills](https://agentskills.io), an open standard. We did not test each skill in them.
Guards are hooks: small programs that refuse a dangerous command. To run a plan, Codex must work
without its sandbox: [read the risk first](docs/FIRST-PLAN.md#in-codex-or-antigravity).

- **Your models.** The policy has profiles for Anthropic, OpenAI, Google and Z.ai. You change the
  company with one setting, and you can [add your own](docs/PROVIDERS.md#add-another-provider).
- **Your account.** Gearbox has no account and no key of its own. It works through the login of
  your agent: a personal plan, a company account or an API key.

[What works in each agent →](docs/PROVIDERS.md#which-agent-can-use-what)

## See it work

An example, shortened. We put a fault in the code of session 1 on purpose. The session says
“done”, one test fails, and Gearbox sends the work back:

```text
> /plan-execute <plan> --auto

s01  Discount rules     Sonnet · high
     agent: DONE
     tests: 1 failed    → back to work
     agent: DONE
     tests: 9 passed    → done
s02  Checkout field     Sonnet · medium
     tests: passed      → done
s03  Finance view       Sonnet · medium
     (same time as s02)
     tests: passed      → done
s04  Switch it on       waits for you
s05  Final check        after s04

     Turn on discount codes
     for all customers now?
     1  Yes, for all customers
     2  For staff only, for one week
     3  Keep them off
```

The plan has its own page, which follows the run. This is the same moment:

<p align="center">
  <picture>
    <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="docs/assets/plan-dashboard-small-dark.png">
    <source media="(max-width: 500px)" srcset="docs/assets/plan-dashboard-small-light.png">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/plan-dashboard-dark.png">
    <img alt="The page of the example plan. Three of five sessions are done. Session 4, Switch on for customers, is next and waits for a person." src="docs/assets/plan-dashboard-light.png" width="840">
  </picture>
</p>

[The full walk-through →](docs/FIRST-PLAN.md)

## How it works

### The right model for each task

One policy file maps each kind of work to a model and to an effort level: how much work the
model puts into an answer. Small work stays cheap. After two failures with the same cause, the
next try gets more effort, then a stronger model.

| Models from | Rename, format | Build, debug | Architecture, security |
|---|---|---|---|
| **Anthropic** | Haiku | Sonnet | Opus |
| **OpenAI** | Luna | Sol | Astra |
| **Google** | Flash Lite | Hydrogen | Neon |
| **Z.ai** | GLM 5.3 Flash | GLM 5.3 Flash | GLM 5.4 |

The models are examples with a date. You change them in the policy file.
[Versions, and how to choose →](docs/PROVIDERS.md) · [How routing works →](ARCHITECTURE.md)

### Large jobs in checked sessions

A plan is a folder in your repo, with its own branch. Each session gets a fresh agent, a clean
context and the right model. Sessions that touch different files can run at the same time.
[How plans work →](docs/PLAN-FRAMEWORK.md)

### “Done” means checked

An agent can say that its work is done. Gearbox counts it only when your tests and the
reviews pass. A script runs the checks, not the agent that did the work. Small review remarks can
stay open, and the report names each one.
[See a check refuse “done” →](docs/FIRST-PLAN.md#5-watch-a-check-refuse-done)

In [Run Board](docs/modules/run-board.md), you choose a block of the building to read its story.
This price rule failed in plan 1 and passed in plan 2:

<p align="center">
  <picture>
    <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="docs/assets/block-story-small-dark.png">
    <source media="(max-width: 500px)" srcset="docs/assets/block-story-small-light.png">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/block-story-dark.png">
    <img alt="One block of the building is chosen: the price in the cart is the price that the customer pays. Its story stands beside it. Not met in plan 1, one test failed: the cart shows 20.00, the payment takes 19.99. Met in plan 2, 14 tests passed." src="docs/assets/block-story-light.png" width="840">
  </picture>
</p>

### A second opinion

With `/adversarial-review`, models of two companies review the same change separately, and you
get one list. [Review modules →](docs/MODULES.md#review-and-decisions)

### Guards for your work

In Claude Code, hooks refuse the git commands that throw away your changed files, such as
`git reset --hard`. Other hooks make heavy test runs wait for each other, and stop Claude Code from
shortening a long conversation in the middle of a task. The checks of a plan are scripts, so they
work in every agent without hooks.
[Safety modules →](docs/MODULES.md#session-safety-and-context)

### One place for what waits for you

Run Board shows the open questions of all your sessions, the state of each plan and each test
run. A click on a plan opens its page. It all runs on your own computer.

<p align="center">
  <picture>
    <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="docs/assets/today-small-dark.png">
    <source media="(max-width: 500px)" srcset="docs/assets/today-small-light.png">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/today-dark.png">
    <img alt="The Today page of Run Board. On top, the coordinator is on until 09:42 tomorrow, with the buttons Pause, Stop, Check tabs and Order. Below it, one question waits: turn on discount codes for all customers now? It has three options, and the second one, for staff only for one week, is recommended. Under the question stands what the session wrote." src="docs/assets/today-light.png" width="840">
  </picture>
</p>

The bar on top is the coordinator: one session that keeps your open plans in order and takes
your answers to the sessions that asked. You start it with `/coordinate` or, if you use Orca, on
this page.

**With [Orca](https://github.com/stablyai/orca)**, Run Board does more. Orca is an open-source app
that runs many agents, each in its own tab. Orca runs the sessions, and Gearbox decides what
they do next. A click on the page then opens the right tab, or puts your answer into it.
[Run Board, `/coordinate` and Orca →](docs/modules/run-board.md)

## Who it is for

- **You build alone** and run more agents than you can check by hand.
- **You lead several products or repos** and cannot sit in each session.
- **You lead a team** that uses different agents. Fork Gearbox, set your policy once, and each
  person installs the same skills and checks.
- **You do not want to depend on one AI company.** Your way of working stays when the model changes.

Everything is files that you can read, change and delete. There is no server of ours. Run Board
shows the sessions of one computer.

## The rules behind it

- **A rule that a script can test becomes a script.** Text alone does not stop an agent.
- **A check must prove that it can fail.** It catches a planted fault before anyone trusts its green.
- **You decide what only you can decide:** money, passwords, taste, and each step with no undo.
- **One source for every agent.** A skill means the same in each of them.

We build Gearbox with Gearbox: its own changes pass its plans, its tests and its reviews.

## What it changes and what it sends

- **Your context.** Each skill, command and agent adds its name and its description to every
  session. Install only what you use.
- **Your computer.** `./install-module` writes into `~/.claude`, where all agents share one copy.
  With `--agent`, it also writes to `~/.agents/skills` or `~/.codex/skills`. It saves a copy of each
  file that it changes. Some modules later keep their own records in `~/.gearbox-state`. A few
  can start scheduled jobs or a local page, after you ask for it.
- **Your code.** A plan works on its own branch and asks before it merges. If the plan has a push as
  one of its steps, you approve that in the draft. With `--auto`, it merges alone when your tests
  and your CI are green.
- **Other companies.** Gearbox collects nothing: there is no account and no server of ours.
  Some parts send your code or files to a second model, for example Codex for
  `/adversarial-review`. You choose them when you install. Web research sends search words.

[What each part sends, and where →](docs/PRIVACY.md)

## Status and help

Each module page gives the status and the limits of the module. The modules run on macOS, Linux and
Windows with WSL 2, and a few need a Mac. The routing file is policy version 2.11.0. Each change
runs through [the checks](.github/workflows/verify.yml): tests, links, and an install into an empty
folder, on Linux and [on Windows](.github/workflows/windows.yml).

Something does not work? [Troubleshooting](docs/TROUBLESHOOTING.md).
Everything else is in [the docs](docs/README.md).

## Contributing

Reports and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first:
the folder `harness/` is generated, so a direct change there is lost. For a security
problem, use [SECURITY.md](SECURITY.md).

## Credits

- `grill-me`, `grill-with-docs`, `tdd`, `improve-codebase-architecture` and
  `setup-matt-pocock-skills` are adapted from
  [mattpocock/skills](https://github.com/mattpocock/skills) (MIT).
- `harness/scripts/repo-profile-cache.py` is adapted from
  [everyinc/compound-engineering-plugin](https://github.com/everyinc/compound-engineering-plugin) (MIT).
- `harness/skills/repo-health/vendor/` holds a pinned copy of Sentry's
  `gha-security-review` skill (Apache-2.0, with its licence).
- The commands for BMAD projects follow the [BMAD method](https://github.com/bmad-code-org/BMAD-METHOD).

[MIT licence](LICENSE)

