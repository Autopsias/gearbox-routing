# Harness modules

`harness/` is a copy of one working setup: skills, slash commands, subagents,
hooks and scripts. It is built on Claude Code, and the cards give Claude Code
paths. Three skills (`adversarial-review`, `plan-harden`, `memo-loop`) also ship
a Codex CLI version in their `codex/` folder; hooks, the status line and
subagent files are Claude Code features. You do not install it as a whole. You pick the
modules you want, and each module has a card that says what it does, what it
needs, and how to install, check and remove it.

To install a module, use its card's file name: `./install-module repo-health`
installs [`modules/repo-health.md`](modules/repo-health.md). Add `--dry-run`
to preview it first ([`INSTALL.md`](INSTALL.md#the-steps-for-one-module)).

To see every skill, command, subagent and hook on one page, with how you
start each one, read [the catalogue](CATALOG.md).

Read [`INSTALL.md`](INSTALL.md) Part 2 first. It has the five rules that apply
to every module: install only what you use, install into `~/.claude`, never
copy `harness/settings.json` or `harness/CLAUDE.md.template` over your own, copy every
path on the card, and read the cautions.

**Status** on each card means:

- **stable** — used daily in the original setup, and its parts are all in this repo.
- **experimental** — works, but tuned to one person's setup or still changing.
- **author-specific** — needs files or tools that only the original setup has.

## Plan and build

| Module | What it does | Platform |
|---|---|---|
| [Plan pipeline](modules/plan-pipeline.md) | Builds a multi-session plan with a dashboard, runs it through subagents with checks, and merges only after your approval. How it works: [the plan framework](PLAN-FRAMEWORK.md) | Any |
| [Open plans](modules/plans-tidy.md) | Puts the open plans of all your repos in one order on one local page, and keeps the order true | macOS, Linux |
| [Spec builder](modules/spec-builder.md) | Writes a vision, brief, PRD, architecture or business case with you, a few questions at a time | Any |
| [Run Board](modules/run-board.md) | Local pages: what waits for you, the state of each plan, test runs, repos and money. A coordinator passes on your answers | **macOS** — answers need the Orca app |
| [Follow-up ledger](modules/follow-ups.md) | Dated checks that outlive the session that made them | Any |
| [BMAD and epic builds](modules/bmad.md) | 52 BMAD method commands and `/epic-dev`, which builds an epic story by story | Any — needs BMAD in your project |

## Review and decisions

| Module | What it does | Platform |
|---|---|---|
| [Adversarial review](modules/adversarial-review.md) | Claude and Codex review code or a plan separately; Claude merges the findings | Needs the Codex CLI |
| [Grilling](modules/grilling.md) | Interviews you about a plan until each decision is settled | Any |
| [Investigation](modules/investigation.md) | `/blindspot` finds traps in unfamiliar code; `/diagnose` takes a hard bug to a fix and a test. Optional `/ontology` and `/state-machine-audit` check domain rules | Any |
| [Council](modules/council.md) | Asks Claude, Codex and Gemini guests the same approved brief and compares their replies | macOS, Linux — needs `gitleaks` |
| [Decision memos](modules/memo-loop.md) | Critiques or drafts a decision memo with a second model | Any — Codex optional |
| [Outside-idea triage](modules/outside-ideas.md) | Judges what an article or repo proposes against your repo | Any |
| [Explainers](modules/eli5.md) | Turns a subject into a story-style HTML page for a named audience | Needs the Artifact tool |
| [Executive summaries](modules/tldr.md) | Turns long sources into a decision-first one-page brief, plus a page, deck or video from the same claims | Any — Chrome for PDF |
| [Video creator](modules/video-creator.md) | Makes a narrated, fact-checked MP4 from a text or a topic | macOS — needs `ffmpeg`; Blender optional |
| [UI design and review](modules/ui-craft.md) | Builds and reviews any UI on Stageshow's design rules, with screenshots and two blind reviewers | Any — needs Node.js; Codex optional |
| [Office trust layer](modules/trust-layer.md) | Checks a memo, deck or workbook before it travels: nine skills, one command (`trust-run`), one verdict, with a second model as hostile reviewer | Any — second model needed; web search optional |

## Code quality and testing

| Module | What it does | Platform |
|---|---|---|
| [Repo health](modules/repo-health.md) | Scores a repo from 0 to 100 on a dashboard, with BLOCKING and ADVISORY findings. Optional: a weekly job that repairs your repos | Any |
| [Repo review](modules/repo-review.md) | Read-only whole-repo review by one or more models that you pick, with a Good / Bad / Ugly report | Any |
| [Rust migration review](modules/rust-migration-review.md) | Read-only go/no-go on moving a repo, or parts of it, to Rust, with effort and risk | Any |
| [Code quality](modules/code-quality.md) | Finds files, functions and complexity over the limits; audits dead code | Any — best on Python |
| [Engineering skills](modules/engineering-skills.md) | Test-driven development, architecture deepening, MCP review, per-repo setup | Any |
| [Flake detective](modules/flake-detective.md) | Proves a test is flaky and finds the cause | Pytest projects |
| [Test and CI commands](modules/test-and-ci.md) | Fix failing tests or CI with parallel subagents; commit, push and get CI green; make CI faster | Any — needs `gh` |
| [Remote test runs](modules/remote-tests.md) | Runs a repo's tests on a fresh machine (GitHub's, your own or AWS) and returns the verdict | macOS, Linux — needs `gh`; can cost money |
| [Support agents](modules/support-agents.md) | The specialist subagents that the commands above use | Any |
| [Safe refactor](modules/safe-refactor.md) | Splits a large file behind a facade, with tests after each step | Any — needs `jq` |

## Session safety and context

| Module | What it does | Platform |
|---|---|---|
| [Git safety guard](modules/git-safety.md) | Blocks commands that throw away uncommitted work | Any |
| [Context compaction policy](modules/compaction.md) | Holds automatic compaction back until a safe moment | macOS, Linux |
| [Status line](modules/statusline.md) | Rate limits, context, cache and model at the bottom of the screen | macOS, Linux — needs `jq` |
| [Small hooks](modules/small-hooks.md) | A reminder for long subagents, two usage logs, and four hooks you can skip | Any |
| [Machine governor](modules/govrun.md) | Makes heavy test runs take turns, and can refuse a heavy run that skips the queue | macOS, Linux |
| [Repo tidy](modules/repo-tidy.md) | Finds what is not merged or left behind in a repo; optional daily clean-up of old worktrees | Any — the daily job is macOS only |
| [Mac care](modules/mac-care.md) | Finds what fills the disk or loads the machine, and proposes tested cuts | **macOS only** |
| [Agent janitor](modules/agent-janitor.md) | Kills leftover agent processes and deletes old temp files, without asking | **macOS only** |

## Cost, routing and authoring

| Module | What it does | Platform |
|---|---|---|
| [Cost and usage](modules/cost-and-usage.md) | Measures what your sessions cost, and what to change in your setup | Any |
| [Routing skills](modules/routing-skills.md) | `/routing-update` and `/routing-retro` for the routing policy | Any |
| [Skill authoring](modules/skill-authoring.md) | Write and score new skills; build mods; share skills with Codex | Any |
| [Utility scripts](modules/utilities.md) | Reports on auto-memory size and MCP server errors | Any |
| [NotebookLM](modules/notebooklm.md) | Drives Google NotebookLM from Claude Code | Any — needs `nlm` |

## Commands and reference

| Module | What it does | Platform |
|---|---|---|
| [General commands](modules/general-commands.md) | `/review`, `/research`, `/wait-what`, `/nextsession`, `/pr`, `/improve` and optional `/glm-bridge` | Any |
| [Reference docs](modules/reference-docs.md) | Background docs, a rule file, the original global instructions, key bindings | Any |

## Not for general use

[The original author's own tooling](modules/author-tooling.md) — deploy
scripts, git hooks for a private repo, and Codex versions of some skills. The
page says what each file is and why it does not work outside that setup.

## Where a module's files come from

Everything under `harness/` comes from a private source repo through an export
script (see [`HARNESS.md`](HARNESS.md)). When the export changes a module, its
card can go out of date. A test in CI (`scripts/test_docs.py`) fails when a
card names a `harness/` path that no longer exists, or when a skill folder has
no card.
