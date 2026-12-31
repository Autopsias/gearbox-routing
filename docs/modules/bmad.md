# BMAD method and epic builds (`/bmad-*`, `/epic-dev`)

Runs the [BMAD method](https://github.com/bmad-code-org/BMAD-METHOD) from slash commands,
from product brief to tested code. `/epic-dev` builds a BMAD epic (a group of stories)
with a subagent for each phase. It writes code, commits, pushes and opens a pull request.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module bmad
```

| | |
|---|---|
| **Status** | Stable, but **does nothing without BMAD installed in your project** |
| **Platform** | Any with `git` |
| **Needs** | A `_bmad/` folder in each project: every command loads its files from there. `/epic-dev` also needs the test and CI commands from [test and CI](test-and-ci.md) (`/ship-tail`, `/ci-orchestrate`). The epic conductor needs the [plan pipeline](plan-pipeline.md). |

## Use it

Start with one of these two commands.

| You type | What happens |
|---|---|
| `/bmad-help` | It tells you the next BMAD step. |
| `/epic-dev 2` | It builds the open stories of epic 2: write the story, implement it, review the code. Then it ships the epic. |

`/epic-dev` reads the stories from `sprint-status.yaml`. Run `/bmad-bmm-sprint-planning`
first to create that file.

| Flag | Effect |
|---|---|
| `--full` | Uses 8 phases for each story, with tests written first. |
| `--auto` | Runs the whole epic without asking you. |
| `--end` | Runs the end-of-epic checks: non-functional requirements, test review and quality gate. |
| `--uat` | Runs user acceptance tests against your deployed system. |
| `--parallel-stories N` | Runs stories that you declared independent at the same time. |
| `--no-ship` | Stops before the push and the pull request. |

To build across several epics, say "conduct the build". The `epic-dev-conductor` skill
follows the build rules in your project's `CLAUDE.md` and stops at your checkpoints.

## Cautions

- **`/epic-dev` can merge its own pull request.** When the epic is done, it runs
  `ship-tail`. That command merges when every check is green, if `merge_when_green.py`
  is installed ([general commands](general-commands.md)). Pass `--no-ship` to stop before the push.
- **`--auto` runs many subagents and asks you nothing.** It commits after each phase of
  each story.
- **The conductor commits and pushes after each story.** It does not start the next story
  while CI is red.
- **The messages of `--uat` name `/epic-dev-uat`, which does not exist.** Type
  `/epic-dev <number> --uat` with the same flags instead.
- **You must type the 52 `bmad-*` commands yourself.** Claude does not start them on its own.

## Install

`./install-module bmad` does the whole install.

Then install BMAD in each project where you use these commands. The epic files name
`npx bmad-method install`. Check the BMAD project's own install guide first.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/agents ~/.claude/skills
cp harness/commands/bmad-*.md harness/commands/epic-dev.md ~/.claude/commands/
cp -R harness/references/epic-dev ~/.claude/references/
cp harness/agents/epic-*.md ~/.claude/agents/
cp -R harness/skills/epic-dev-conductor ~/.claude/skills/
```

</details>

## Check it works

In a project that has `_bmad/`, type `/bmad-help`. It tells you the next step.
Type `/epic-dev` with no epic number: it prints its usage line.

## Remove

```bash
rm ~/.claude/commands/bmad-*.md ~/.claude/commands/epic-dev.md ~/.claude/agents/epic-*.md
rm -r ~/.claude/references/epic-dev ~/.claude/skills/epic-dev-conductor
```

## Files

`harness/commands/bmad-*.md` holds 52 commands. Each one loads a BMAD file from your project.

| Group | Count | What is in it |
|---|---|---|
| `bmad-agent-*` | 11 | Roles: analyst, architect, developer, product manager, QA, scrum master, tech writer, UX designer and others. |
| `bmad-bmm-*` | 24 | Planning and build: product brief, architecture, UX design, epics and stories, dev story, code review, sprint planning, retrospective, research, diagrams. |
| `bmad-tea-*` | 9 | Test architecture: ATDD (acceptance tests first), test design, test review, traceability, NFR, CI, framework. |
| Other `bmad-*` | 8 | `bmad-help`, `bmad-brainstorming`, `bmad-party-mode`, `bmad-shard-doc`, `bmad-index-docs`, `bmad-review-adversarial-general` and two editorial reviews. |

The epic build adds:

- `harness/commands/epic-dev.md` and `harness/references/epic-dev/`: the command and its phase files.
- `harness/agents/epic-*.md`: 9 subagents. They are the story creator, story validator, ATDD writer, implementer, code reviewer, test expander, test reviewer, quality gate and test fixer.
- `harness/skills/epic-dev-conductor/`: runs `/epic-dev` across epics.
