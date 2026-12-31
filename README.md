<h1 align="center">Gearbox</h1>

<p align="center">
  <strong>The right gear for every task, and proof before “done”.</strong>
</p>

<p align="center">
  <a href="https://github.com/Autopsias/gearbox-routing/actions/workflows/verify.yml"><img alt="Checks" src="https://img.shields.io/github/actions/workflow/status/Autopsias/gearbox-routing/verify.yml?label=checks"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-555"></a>
</p>

Gearbox is a set of tools for AI coding agents. It gives each task the model and the
effort that it needs. It splits large jobs into sessions that must pass their checks.
It lets a second model look for what the first one missed.

It is built for Claude Code, and parts of it work in [Codex and Antigravity](#works-with).
You install only the parts that you want.

<p align="center">
  <a href="#start">Start</a> ·
  <a href="#see-it-work">See it work</a> ·
  <a href="#what-you-get">What you get</a> ·
  <a href="#choose-your-parts">Choose</a> ·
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

## Is it for you?

**Yes**, if you use Claude Code every day, pay for your models, and want proof before
you trust “done”.

**No**, if you want one package that installs everything, or a stable API with support.
The modules are a copy of one person's daily setup, and they change with it.

## Start

You need `git`, `bash`, `jq` and Python 3, and [Claude Code](https://code.claude.com/docs).

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing

# show each step, change nothing
./install-module --dry-run git-safety

# install a guard for git, and a status line
./install-module git-safety statusline
```

Start a new Claude Code session. A status line now shows your limits, the context and the
model. When Claude tries to throw away work that you did not commit, it gets this:

```text
BLOCKED: `git reset --hard` would discard
1 tracked modification(s) in ~/code/acorn-shop.
```

Then take one of these steps:

- **[Get started](docs/GETTING-STARTED.md)**: test the guard, then add the model routing. 10 minutes.
- **[Run your first plan](docs/FIRST-PLAN.md)**: give Gearbox a job that is too large for one chat.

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

## What you get

### The right model for each task

One policy file maps five kinds of work to a model and an effort level. Small work
stays cheap. After two failures with the same cause, the next try gets more effort,
then a stronger model.

| Kind of work | Example | Model · effort |
|---|---|---|
| `mechanical` | rename, format, edit a text | Haiku · low |
| `standard_build` | one more form, like the ones you have | Sonnet · medium |
| `agentic_build` | many files, a bug with no clear cause | Sonnet · high |
| `deep_reasoning` | architecture, security | Opus · high |
| `linchpin` | one chance, no undo | Opus · high |

These are the example models for Anthropic. For OpenAI, Gemini or Z.ai you change one line.
[Models of each company →](docs/PROVIDERS.md) · [How routing works →](ARCHITECTURE.md)

### Large jobs in checked sessions

`/plan-builder` splits a large job into sessions. `/plan-execute` gives each session a fresh
agent with a clean context and the right model. Sessions that touch different files run at
the same time.
[How plans work →](docs/PLAN-FRAMEWORK.md)

### “Done” means checked

An agent can say that its work is done. Gearbox counts it only when your tests and the
reviews pass. If they fail, the work goes back with the reason.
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

With `/adversarial-review`, Claude and OpenAI's Codex review the same change separately. You
get one list. `/council` asks Claude, Codex and Gemini one question and shows where they
disagree.
[Review modules →](docs/MODULES.md#review-and-decisions)

### Guards for your work

Hooks refuse commands that destroy uncommitted work, make heavy test runs take turns, and
keep the context from being compacted at a bad moment.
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

### Other modules

[Repo health scores](docs/modules/repo-health.md) ·
[repairs for slow CI](docs/modules/test-and-ci.md) ·
[cost reports](docs/modules/cost-and-usage.md) ·
[checks before you send an important document](docs/modules/trust-layer.md) ·
[every part, one line each](docs/CATALOG.md)

## Choose your parts

Each part is a module. Its page says what it needs, how to check it and how to remove it.
Install one or more with `./install-module <names>`. Some need a few more steps: their
page has them.

| You want | Install → then type |
|---|---|
| The right model for each task | `./install.sh`, as in [Get started](docs/GETTING-STARTED.md#4-give-each-task-its-own-model) |
| Small, safe wins | `git-safety` `statusline` → they work by themselves |
| Large jobs in checked sessions | `plan-pipeline` → `/plan-builder <your job>` |
| A second opinion on code | `adversarial-review` → `/adversarial-review` |
| A healthy repo | `repo-health` `code-quality` → `/repo-health` |
| Faster CI | `test-and-ci` → `/ci-speed` |
| To know code before you touch it | `investigation` → `/blindspot <folder>` |
| To see what your sessions cost | `cost-and-usage` → `/cost-audit` |
| Many sessions on one computer | `plan-pipeline` `govrun` `follow-ups` `run-board` → [Run Board, then `/coordinate`](docs/modules/run-board.md#install) |
| A long document as a short brief | `tldr` → `/tldr <file>` |

Install only what you use. Each skill, command and agent adds its name and its description to
every session. [All modules →](docs/MODULES.md)

## Works with

| Tool | What works |
|---|---|
| **Claude Code** | Everything. Gearbox is built and used on it every day. |
| **OpenAI Codex CLI** | Routing, the plan runner, and Codex versions of 21 skills. [Setup](docs/MODULES.md#use-a-module-in-codex) |
| **Google Antigravity** | Routing and four skills. [Setup](docs/INSTALL.md#install-the-routing-policy) |
| **[Orca](https://github.com/stablyai/orca)** | Optional. Run Board opens the tabs of Orca and puts your answers into them. [What it adds](docs/modules/run-board.md#with-orca) |
| **Your own tool or CI** | The policy is a YAML file, and one Python function reads it. [Integration](docs/INTEGRATION.md) |

Hooks, the status line and agent files work only in Claude Code. The modules run on macOS and
Linux. A few need a Mac, and their pages say so.

## What it changes and what it sends

- **Your computer.** `./install-module` writes only into `~/.claude`, and saves a copy of each
  file that it changes. Some modules later keep their own records in `~/.gearbox-state`. A few
  can start scheduled jobs or a local page, after you ask for it.
- **Your code.** A plan works on its own branch and asks before it merges. With `--auto`, it
  merges alone when your tests and your CI are green.
- **Other companies.** Gearbox collects nothing: there is no account and no server of ours.
  Some parts send your code or files to a second model, for example Codex for
  `/adversarial-review`. You choose them one by one.

[What each part sends, and where →](docs/PRIVACY.md)

## Status and help

Each module page says if the module is stable or experimental. The example routing policy is
policy version 2.11.0. Each change runs through
[the checks](.github/workflows/verify.yml): tests, links, and an install into an empty folder.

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
