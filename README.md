<h1 align="center">Gearbox</h1>

<p align="center">
  <strong>The right gear for every task.</strong><br>
  A toolkit for people who give real work to AI coding agents.
</p>

<p align="center">
  <a href="https://github.com/Autopsias/gearbox-routing/actions/workflows/verify.yml"><img alt="Checks" src="https://img.shields.io/github/actions/workflow/status/Autopsias/gearbox-routing/verify.yml?label=checks"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-blue"></a>
  <a href="#works-with"><img alt="Works with Claude Code, Codex and Antigravity" src="https://img.shields.io/badge/works%20with-Claude%20Code%20%C2%B7%20Codex%20%C2%B7%20Antigravity-ff6a1f"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img alt="A gear lever moves to a different gear for each task. A small rename gets Haiku at low effort. A hard bug gets Sonnet at high effort. A move of all customer records gets Opus at high effort. When a test fails, the work goes back." src="docs/assets/hero-light.svg" width="880">
  </picture>
</p>

Gearbox gives each task the model and the effort it needs, splits large jobs into
sessions that must pass their checks, and lets a second model look for what the
first one missed. You install only the parts you want, one command each.

<p align="center">
  <a href="#start">Start</a> ·
  <a href="#what-you-get">What you get</a> ·
  <a href="#see-it-work">See it work</a> ·
  <a href="#choose-your-parts">Choose your parts</a> ·
  <a href="#what-it-may-touch">What it may touch</a> ·
  <a href="docs/README.md">Docs</a>
</p>

## Start

You need `git`, `bash`, `jq` and Python 3, and [Claude Code](https://code.claude.com/docs).

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing
./install-module --dry-run git-safety     # shows each step, changes nothing
./install-module git-safety statusline    # a guard for git, and a status line
```

Start a new Claude Code session. A status line now shows your limits, the context
and the model. Ask Claude to run `git reset --hard` while you have uncommitted work:

```text
BLOCKED: `git reset --hard` would discard 1 tracked modification(s) in ~/code/acorn-shop.
```

Then take one of these steps:

- **[Get started](docs/GETTING-STARTED.md)**: add the model routing, in 10 minutes.
- **[Run your first plan](docs/FIRST-PLAN.md)**: give Gearbox a job that is too large for one chat.

## What you get

### The right model for each task

One policy file maps five kinds of work, from a rename to a decision with no undo,
to a model and an effort level. Small work stays cheap. After two failures with the
same cause, the next try gets more effort, then a stronger model.
[How routing works →](ARCHITECTURE.md)

### Large jobs that keep their thread

`/plan-builder` turns a large job into sessions. `/plan-execute` gives each session
a fresh agent, a clean context and the model it needs. Sessions that touch
different files run at the same time.
[How plans work →](docs/PLAN-FRAMEWORK.md)

### “Done” means checked

An agent can say that its work is done. Gearbox counts it only when your tests and
the reviews pass. If they fail, the work goes back with the reason.
[See it happen →](docs/FIRST-PLAN.md#5-watch-a-check-refuse-done)

### A second model that disagrees

`/adversarial-review` lets Claude and OpenAI's Codex review the same change
separately, then merges what they found. `/council` asks Claude, Codex and Gemini
one question and shows where they disagree.
[Review modules →](docs/MODULES.md#review-and-decisions)

### Guards for your work

Hooks refuse commands that destroy uncommitted work, make heavy test runs take
turns, and keep the context from being compacted at a bad moment.
[Safety modules →](docs/MODULES.md#session-safety-and-context)

### One page for what waits for you

Run Board shows the open questions of all your sessions, the state of each plan and
each test run. It runs on your own computer.
[Run Board →](docs/modules/run-board.md)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/today-dark.png">
    <img alt="The Today page of Run Board. One question waits: turn on discount codes for all customers now? It has three options, one of them recommended, and the report of the session beside it. Below it: what each tab does, and the plans of today." src="docs/assets/today-light.png" width="880">
  </picture>
</p>

There is more: [repo health scores](docs/modules/repo-health.md),
[slow CI repairs](docs/modules/test-and-ci.md),
[checks for board papers](docs/modules/trust-layer.md),
[cost reports](docs/modules/cost-and-usage.md) and
[narrated videos](docs/modules/video-creator.md).
[The catalogue](docs/CATALOG.md) lists every part, one line each.

## See it work

A shortened record of a real run of an example plan. The second line shows the
moment that matters: the agent said “done”, and the test said no.

```text
> /plan-execute _plans/discount-codes-at-checkout --auto

s01  Discount rules            agentic_build  → Sonnet · high
     agent: DONE               tests: 1 failed, 8 passed   → back to work
     agent: DONE               tests: 9 passed             → done
s02  Code field in checkout    standard_build → Sonnet · medium   → done
s03  Finance view              standard_build → Sonnet · medium   → done   (same time as s02)
s04  Switch on for customers   waits for you

     Customers see this change. Turn on discount codes for all customers now?
       1. Yes, turn them on for all customers
       2. Turn them on for staff only for one week
       3. Keep them off
```

The plan has its own page, which follows the run:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/plan-dashboard-dark.png">
    <img alt="The page of the example plan. One of five sessions is done, two are in progress. A row of three steps explains the plan: rules, screens, release." src="docs/assets/plan-dashboard-light.png" width="880">
  </picture>
</p>

[The full walk-through →](docs/FIRST-PLAN.md)

## Say it, and this happens

You use Gearbox inside a normal session. Type the command, or say it in your own words.

| You say | What happens |
|---|---|
| “Build a plan for moving our invoices to the new API” | `/plan-builder` asks about the job, then writes a plan with its own page and one prompt for each session |
| `/plan-execute _plans/<folder>` | Each session runs in a fresh agent and must pass its checks. The run stops at each question for you |
| `/adversarial-review` | Two models review your change separately. You get one list, with the worst fault first |
| `/repo-health` | You get a score from 0 to 100, and what to repair first |
| “What am I walking into in `billing/`?” | `/blindspot` reads the history and the code, and reports the traps before you edit |
| `/ci-speed` | It measures where your CI time goes, and proves each repair with a run |
| `/tldr` with a long PDF | You get a short brief with the decision first. Each number comes from the source |
| “How much do my sessions cost?” | `/cost-audit` reads your local records: cache use, effort, and dollars for each model |

## Choose your parts

Each part is a module with its own page: what it needs, how to check it, how to remove it.

| You want | Install |
|---|---|
| Small, safe wins | `./install-module git-safety statusline` |
| Large jobs as checked sessions | `./install-module plan-pipeline` |
| A second opinion on code | `./install-module adversarial-review` |
| A healthy repo | `./install-module repo-health code-quality test-and-ci support-agents` |
| Many sessions on one Mac | `./install-module plan-pipeline govrun follow-ups run-board` |
| Papers for a board or a client | `./install-module trust-layer tldr` |
| The right model for each task | `./install.sh`, see [Get started](docs/GETTING-STARTED.md) |

[All modules →](docs/MODULES.md) · `./install-module --list` shows them in your terminal.

Install only what you use. Each skill, command and agent adds its name and its
description to every session.

## How it fits together

```mermaid
flowchart LR
    T["Your task"] --> R{"Routing policy<br/>five kinds of work"}
    R -->|small and clear| H["Haiku · low"]
    R -->|a known pattern| S["Sonnet · medium"]
    R -->|many files| S2["Sonnet · high"]
    R -->|no undo| O["Opus · high"]
    H & S & S2 & O --> C{"Checks<br/>tests · reviews"}
    C -->|pass| D["Done"]
    C -->|fail| B["Back, with the reason"]
    B --> R
```

The same five kinds of work have a profile for four providers. With the Anthropic
example profile:

| Kind of work | Example | Model · effort |
|---|---|---|
| `mechanical` | rename, format, doc edit | Haiku · low |
| `standard_build` | a form like the others, wiring | Sonnet · medium |
| `agentic_build` | many files, a bug with no clear cause | Sonnet · high |
| `deep_reasoning` | architecture, security, a hard root cause | Opus · high |
| `linchpin` | one chance, no undo | Opus · high |

To use another provider, you change one line. The [provider guide](docs/PROVIDERS.md)
has the model names, the prices and the dates of the last check.

## Works with

| | What works |
|---|---|
| **Claude Code** | Everything. Gearbox is built and used on it every day. |
| **OpenAI Codex CLI** | Routing (`./install.sh --platform codex`), the plan runner, and Codex versions of 21 skills. [Codex setup](docs/MODULES.md#use-a-module-in-codex) |
| **Google Antigravity** | Routing (`./install.sh --platform antigravity`) and two repo reviews. |
| **Your own tool or CI** | The policy is a YAML file, and the resolver is one Python function with no dependencies. [Integration guide](docs/INTEGRATION.md) |

Hooks, the status line and agent files are Claude Code features. The routing
policy has profiles for Anthropic, OpenAI, Gemini and Z.ai.

## What it may touch

- **Your computer.** `./install-module` writes only inside `~/.claude`. It saves a
  copy of each file that it changes, and `--dry-run` shows every step first.
- **Your code.** A plan works on its own branch and asks before it merges. With `--auto`, it
  merges alone when your tests and your CI are green.
- **Other companies.** Gearbox has no server and collects nothing. Some parts send
  your code or files to a second model, for example Codex for `/adversarial-review`.
  You choose them one by one.

[What each part sends, and where →](docs/PRIVACY.md)

## Is it for you?

**Yes**, if you use Claude Code every day, pay for your models, and want proof
before you trust “done”.

**No**, if you want one package that installs everything, or a stable API with
support. The modules are a copy of one person's daily setup, and they change with it.

**Status.** The routing framework is at policy version 2.11.0. Each module page says
if the module is stable, experimental or tied to the author's setup. Each change
runs through [the checks](.github/workflows/verify.yml): tests, links, and an
install into an empty folder.

## Documentation

| I want to… | Read |
|---|---|
| Install my first parts | [Get started](docs/GETTING-STARTED.md) |
| Run a large job | [Your first plan](docs/FIRST-PLAN.md) |
| Repair a problem | [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Find a skill, command or hook | [Catalogue](docs/CATALOG.md) |
| Read everything else | [All docs](docs/README.md) |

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
- The epic commands follow the [BMAD method](https://github.com/bmad-code-org/BMAD-METHOD).

[MIT licence](LICENSE)
