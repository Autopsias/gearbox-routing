# Modules

A module is one useful thing with all its files: a skill, a command, a guard, or a few that
belong together. You choose the ones you want. Nothing depends on the full set.

```bash
./install-module --list                  # every module, one line each
./install-module --dry-run statusline    # show what it changes, change nothing
./install-module statusline              # install it
./install-module --remove statusline     # take out its settings, print the delete steps
```

Each name below opens a card: what the module does, what it needs, how to check that it
works, how to remove it, and its cautions. Looking for one command?
[The catalogue](CATALOG.md) has them all.

**Start with these three:** [Status line](modules/statusline.md),
[Git safety guard](modules/git-safety.md) and [Repo health](modules/repo-health.md). You see
the result in minutes.

Modules run on macOS and Linux with Claude Code, `git` and `python3`. **Also needs** lists
what comes on top. Some modules send your code or text to another company:
[see which ones](PRIVACY.md).

## Plan and build

| Module | What it does | Also needs |
|---|---|---|
| [Plan pipeline](modules/plan-pipeline.md) | Turns a large job into sessions, runs them in subagents and checks each result. [How plans work](PLAN-FRAMEWORK.md) | Codex for second-company reviews |
| [Open plans in one order](modules/plans-tidy.md) | Puts the open plans of all your repos in one numbered order, on one page | |
| [Spec builder](modules/spec-builder.md) | Writes a vision, brief, requirements document or architecture with you, a few questions at a time | |
| [Run Board](modules/run-board.md) | Local pages that show what waits for you, how each plan goes, and let you answer | Orca to answer a tab; macOS for its scheduled jobs |
| [Follow-up ledger](modules/follow-ups.md) | Keeps dated checks, so a check does not die with the session that made it | |
| [BMAD and epic builds](modules/bmad.md) | 52 commands of the BMAD method, and `/epic-dev`, which builds an epic story by story | BMAD in your project |

## Review and decisions

| Module | What it does | Also needs |
|---|---|---|
| [Adversarial review](modules/adversarial-review.md) | Two models of two companies review your code or plan, apart from each other | Codex |
| [Grilling](modules/grilling.md) | Interviews you about a plan until each decision is settled | |
| [Investigation](modules/investigation.md) | `/blindspot` finds the traps in code that you do not know. `/diagnose` takes a hard bug to a fix and a test | |
| [Council](modules/council.md) | Asks Claude, Codex and Gemini the same question and compares the answers | `gitleaks`, and the command line of each guest |
| [Decision memos](modules/memo-loop.md) | Finds what is weak in your decision memo. It never rewrites it | Codex, or another chat app |
| [Outside-idea triage](modules/outside-ideas.md) | Tells you which ideas of an article, video or repo are worth adding to yours | |
| [Explainers](modules/eli5.md) | Explains a subject as a story-style page for the readers that you name | Artifacts in Claude Code |
| [Executive summaries](modules/tldr.md) | Turns long documents into a brief that puts the decision first | Chrome for PDF |
| [Video creator](modules/video-creator.md) | Makes a narrated video from an article, a PDF or a topic | macOS, `ffmpeg` |
| [UI design and review](modules/ui-craft.md) | Designs and reviews user interfaces from screenshots | Node.js, Chrome; Codex for a second reviewer |
| [Office trust layer](modules/trust-layer.md) | Checks a memo, deck or workbook before it goes to a board or a client | A second model |

## Code quality and testing

| Module | What it does | Also needs |
|---|---|---|
| [Repo health](modules/repo-health.md) | Scores your repo from 0 to 100, and shows what to fix now and what can wait | |
| [Repo review](modules/repo-review.md) | Tells you what is good, bad and ugly in a repo, and what to do first | |
| [Rust migration review](modules/rust-migration-review.md) | Tells you if your repo, or a part of it, should move to Rust, and at what cost | |
| [Code quality](modules/code-quality.md) | Finds code that is too large or too complex, and code that you can delete | Best on Python |
| [Engineering skills](modules/engineering-skills.md) | Tests first, a better structure, and a review of your MCP server | |
| [Flake detective](modules/flake-detective.md) | Proves that a test is flaky, finds the cause and suggests the fix | `pytest` |
| [Test and CI commands](modules/test-and-ci.md) | Repairs failing tests and red CI in parallel, and takes your branch to a green pull request | `gh` |
| [Remote test runs](modules/remote-tests.md) | Runs your tests on a fresh machine, so yours stays free | `gh`; can cost money |
| [Support agents](modules/support-agents.md) | Specialist subagents for lint, security, CI, root causes and AWS | |
| [Safe refactor](modules/safe-refactor.md) | Splits a large file into modules and runs your tests after each step | `jq` |

## Session safety and context

| Module | What it does | Also needs |
|---|---|---|
| [Git safety guard](modules/git-safety.md) | Stops a git command that throws away your uncommitted work | |
| [Context compaction policy](modules/compaction.md) | Keeps Claude Code from compacting your conversation in the middle of your work | |
| [Status line](modules/statusline.md) | Shows rate limits, context, cache and model at the bottom of Claude Code | `jq` |
| [Small hooks](modules/small-hooks.md) | Reports subagents that run long, and logs which skills you use | |
| [Machine governor](modules/govrun.md) | Makes heavy test runs take turns, so they do not use all your memory | |
| [Repo tidy](modules/repo-tidy.md) | Finds what is not merged or left behind, and cleans it up after one yes | macOS for the daily job |
| [Mac care](modules/mac-care.md) | Finds what fills your Mac's disk or slows it down | macOS |
| [Agent janitor](modules/agent-janitor.md) | Stops leftover agent processes and deletes their temp files, without asking | macOS |

## Cost, routing and authoring

| Module | What it does | Also needs |
|---|---|---|
| [Cost and usage](modules/cost-and-usage.md) | Shows what your sessions cost and what to change in your setup | |
| [Routing skills](modules/routing-skills.md) | Finds where a task got a model that was too strong or too weak, and corrects the policy | |
| [Skill authoring](modules/skill-authoring.md) | Helps you write a skill that scores well on a checklist, and shares skills with Codex | |
| [Utility scripts](modules/utilities.md) | Finds memory files that are too large and MCP servers that fail | |
| [NotebookLM](modules/notebooklm.md) | Works in Google NotebookLM for you: notebooks, sources, audio overviews | `nlm` |

## Commands and reference

| Module | What it does | Also needs |
|---|---|---|
| [General commands](modules/general-commands.md) | Short daily commands: `/review`, `/pr`, `/research`, `/wait-what`, `/nextsession`, `/improve` | `gh` for `/pr` |
| [Reference docs](modules/reference-docs.md) | Background files: a guide to research tools, a rule for reviews, key bindings | |

## Use a module in Codex

Hooks, the status line and subagent files work only in Claude Code. 21 skills also have a
version for the Codex command line, in `harness/skills/<name>/codex/`:

`adversarial-review` · `ci-orchestrate` · `code-quality` · `commit-orchestrate` ·
`epic-dev-conductor` · `flake-detective` · `improve-harness` · `memo-loop` ·
`myusage-self-assessment` · `nlm-skill` · `plan-builder` · `plan-execute` · `plan-harden` ·
`review` · `routing-retro` · `routing-update` · `ship-tail` · `spec-builder` ·
`test-orchestrate` · `trust-run` · `usertestgates`

Most of them share their scripts with the Claude version, so you install both:

1. Install the module: `./install-module plan-pipeline`
2. Copy the Codex version of each skill:

   ```bash
   mkdir -p ~/.codex/skills/plan-execute
   cp -R harness/skills/plan-execute/codex/. ~/.codex/skills/plan-execute/
   ```

3. Start a new Codex session.

To give Codex your other Claude skills too, use
[`/codex-skill-sync`](modules/skill-authoring.md). For the routing table in Codex, see
[install](INSTALL.md#install-the-routing-policy).

## Which modules are ready for you?

Each card has a **Status**:

- **stable**: in daily use, and all its files are here.
- **experimental**: it works, but it was tuned for one person's setup or still changes.

Some files are only for the original author.
[The list](modules/author-tooling.md) says what they are and why you do not need them.
Where the modules come from: [HARNESS.md](HARNESS.md).
