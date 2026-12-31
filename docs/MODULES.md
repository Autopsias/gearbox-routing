# Modules

A module is a small set of tools that you install by itself: a skill, a command, a guard, or a few
that belong together. You choose the ones you want. Nothing depends on the full set.

In your copy of Gearbox ([how to get it](GETTING-STARTED.md#1-get-gearbox)):

```bash
# every module, one line each
./install-module --list

# show each step, change nothing
./install-module --dry-run statusline

# install it
./install-module statusline

# take out its settings, print the delete steps
./install-module --remove statusline
```

Each name below opens a card: what the module does, what it needs, how to check that it
works, how to remove it, and its cautions. Looking for one command?
[The catalogue](CATALOG.md) has them all.

**Start with these:** [Investigation](modules/investigation.md), then
[Repo health](modules/repo-health.md). In Claude Code, also the
[Git safety guard](modules/git-safety.md) and the [Status line](modules/statusline.md). You see the
result in minutes.

Modules run on macOS, Linux and [Windows with WSL 2](INSTALL.md#on-windows), with `git`, `python3` and
your agent. On a card, Linux includes WSL 2. Each line on this page is for
Claude Code. For Codex, Antigravity, Cursor and others,
[add `--agent`](#use-a-module-in-another-agent). **Needs** names what a module needs besides these. Some modules send your code or text to another company:
[see which ones](PRIVACY.md).

Each card has a **Status**. *Stable*: it is in daily use. *Experimental*: it works, and it
can still change. [Some files](modules/author-tooling.md) are tools of the maintainers, and you do not
need them.

**On this page:**

- [Plan and build](#plan-and-build)
- [Review and decisions](#review-and-decisions)
- [Code quality and testing](#code-quality-and-testing)
- [Session safety and context](#session-safety-and-context)
- [Cost, routing and authoring](#cost-routing-and-authoring)
- [Commands and reference](#commands-and-reference)
- [Use a module in another agent](#use-a-module-in-another-agent)

## Plan and build

| Module | What it does |
|---|---|
| [Plan pipeline](modules/plan-pipeline.md) | Turns a large job into sessions, runs them in subagents and checks each result. [How plans work](PLAN-FRAMEWORK.md). **Needs** Codex and `gitleaks`, only for reviews by a second model |
| [Open plans in one order](modules/plans-tidy.md) | Puts the open plans of all your repos in one numbered order, on one page |
| [Spec builder](modules/spec-builder.md) | Writes a vision, brief, requirements document or architecture with you, a few questions at a time |
| [Run Board](modules/run-board.md) | Local pages that show what waits for you and how each plan goes. `/coordinate` keeps the open plans in order. **Needs** `gh`, `jsonschema`, and the modules `plan-pipeline`, `govrun` and `follow-ups`. Better with [Orca](modules/run-board.md#with-orca) |
| [Follow-up ledger](modules/follow-ups.md) | Keeps dated checks, so a check does not die with the session that made it |
| [BMAD and epic builds](modules/bmad.md) | For projects that use the [BMAD method](https://github.com/bmad-code-org/BMAD-METHOD): its 52 commands, and `/epic-dev`, which builds a large feature part by part. **Needs** BMAD in your project |

## Review and decisions

| Module | What it does |
|---|---|
| [Adversarial review](modules/adversarial-review.md) | Two models of two companies review your code or plan, apart from each other. **Needs** Codex |
| [Grilling](modules/grilling.md) | Interviews you about a plan until each decision is settled |
| [Investigation](modules/investigation.md) | `/blindspot` finds the traps in code that you do not know. `/diagnose` takes a hard bug to a fix and a test |
| [Council](modules/council.md) | Asks Claude, Codex and Gemini the same question and compares the answers. **Needs** `gitleaks`, and the command line of each guest |
| [Decision memos](modules/memo-loop.md) | Finds what is weak in your decision memo. It never rewrites it. **Needs** Codex, or another chat app |
| [Outside-idea triage](modules/outside-ideas.md) | Tells you which ideas of an article, video or repo are worth adding to yours |
| [Explainers](modules/eli5.md) | Explains a subject as a story-style page for the readers that you name. **Needs** Artifacts in Claude Code |
| [Executive summaries](modules/tldr.md) | Turns long documents into a brief that puts the decision first. **Needs** Chrome for PDF |
| [Video creator](modules/video-creator.md) | Makes a narrated video from an article, a PDF or a topic. **Needs** macOS, `ffmpeg` |
| [UI design and review](modules/ui-craft.md) | Designs and reviews user interfaces from screenshots. **Needs** Node.js, Chrome; Codex for a second reviewer |
| [Office trust layer](modules/trust-layer.md) | Checks a memo, deck or workbook before it goes to a board or a client. **Needs** a second model |

## Code quality and testing

| Module | What it does |
|---|---|
| [Repo health](modules/repo-health.md) | Scores your repo from 0 to 100, and shows what to fix now and what can wait |
| [Repo review](modules/repo-review.md) | Tells you what is good, bad and ugly in a repo, and what to do first |
| [Rust migration review](modules/rust-migration-review.md) | Tells you if your repo, or a part of it, should move to Rust, and at what cost |
| [Code quality](modules/code-quality.md) | Finds code that is too large or too complex, and code that you can delete. Best on Python |
| [Engineering skills](modules/engineering-skills.md) | Writes the test before the code, improves the structure of old code, and reviews your MCP server |
| [Flake detective](modules/flake-detective.md) | Proves that a test is flaky, finds the cause and suggests the fix. **Needs** `pytest` |
| [Test and CI commands](modules/test-and-ci.md) | Repairs failing tests and red CI in parallel, and takes your branch to a green pull request. **Needs** `gh` |
| [Remote test runs](modules/remote-tests.md) | Runs your tests on a fresh machine, so yours stays free. **Needs** `gh`; can cost money |
| [Support agents](modules/support-agents.md) | Specialist subagents for lint, security, CI, root causes and AWS |
| [Safe refactor](modules/safe-refactor.md) | Splits a large file into modules and runs your tests after each step. **Needs** `jq` |

## Session safety and context

| Module | What it does |
|---|---|
| [Git safety guard](modules/git-safety.md) | Stops a git command that throws away your uncommitted work |
| [Context compaction policy](modules/compaction.md) | Keeps Claude Code from compacting your conversation in the middle of your work |
| [Status line](modules/statusline.md) | Shows rate limits, context, cache and model at the bottom of Claude Code. **Needs** `jq` |
| [Small hooks](modules/small-hooks.md) | Reports subagents that run long, and logs which skills you use |
| [Machine governor](modules/govrun.md) | Makes heavy test runs take turns, so they do not use all your memory |
| [Repo tidy](modules/repo-tidy.md) | Finds what is not merged or left behind, and cleans it up after one yes. An optional daily job cleans up without a question. **Needs** `gh`, `lsof` |
| [Mac care](modules/mac-care.md) | Finds what fills your Mac's disk or slows it down. **Needs** macOS |
| [Agent janitor](modules/agent-janitor.md) | Stops leftover agent processes and deletes their temp files, without asking. On Linux it runs only the daily job of Repo tidy: the rest **needs** macOS |

## Cost, routing and authoring

| Module | What it does |
|---|---|
| [Cost and usage](modules/cost-and-usage.md) | Shows what your sessions cost and what to change in your setup |
| [Routing skills](modules/routing-skills.md) | Finds where a task got a model that was too strong or too weak, and corrects the policy |
| [Skill authoring](modules/skill-authoring.md) | Helps you write a skill that scores well on a checklist, and shares skills with Codex |
| [Utility scripts](modules/utilities.md) | Finds memory files that are too large and MCP servers that fail |
| [NotebookLM](modules/notebooklm.md) | Works in Google NotebookLM for you: notebooks, sources, audio overviews. **Needs** `nlm` |

## Commands and reference

| Module | What it does |
|---|---|
| [General commands](modules/general-commands.md) | Short daily commands: `/review`, `/pr`, `/research`, `/wait-what`, `/nextsession`, `/improve`. **Needs** `gh` for `/pr` |
| [Reference docs](modules/reference-docs.md) | Background files: a guide to research tools, a rule for reviews, key bindings |

## Use a module in another agent

Add `--agent` to the install command. This is the plan pipeline for Codex:

```bash
./install-module --agent codex plan-pipeline
```

Use `--agent antigravity` for Antigravity, and `--agent other` for Cursor, Gemini CLI, GitHub Copilot,
OpenCode and each other agent that reads [Agent Skills](https://agentskills.io).
[What it writes, and where](INSTALL.md#modules-in-each-agent)

Hooks, the status line and subagent files work only in Claude Code.

### Skills with a Codex version

In other agents, a short file maps the tools of Claude Code to the tools of the agent. For Codex, 21
skills have a version of their own, in `harness/skills/<name>/codex/`. The installer picks it:

`adversarial-review` · `ci-orchestrate` · `code-quality` · `commit-orchestrate` ·
`epic-dev-conductor` · `flake-detective` · `improve-harness` · `memo-loop` ·
`myusage-self-assessment` · `nlm-skill` · `plan-builder` · `plan-execute` · `plan-harden` ·
`review` · `routing-retro` · `routing-update` · `ship-tail` · `spec-builder` ·
`test-orchestrate` · `trust-run` · `usertestgates`

To give Codex the skills that you wrote yourself, use
[`/codex-skill-sync`](modules/skill-authoring.md). For the routing table in each agent, see
[install](INSTALL.md#install-the-routing-policy).

Where the modules come from: [HARNESS.md](HARNESS.md).
