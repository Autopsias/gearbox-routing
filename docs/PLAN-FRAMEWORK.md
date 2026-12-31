# How plans work

A large job can go wrong in one long chat. The context fills up, the agent loses track, and
"done" means only that the agent says so. A plan solves this: it splits the job into
**sessions**, runs each one in a fresh subagent on the right model, and checks the result
before it counts.

New here? [Your first plan](FIRST-PLAN.md) takes you through one from start to finish. This
page explains the parts.

**Use a plan** for a job with more than about 6 separate pieces. For a smaller job, one normal chat
is faster.

**What it costs.** Each session is one agent run, and each review is one more. A plan of ten
sessions with one review each is 20 runs or more. The routing policy keeps the easy sessions on cheap models, and
[`/cost-audit`](modules/cost-and-usage.md) shows what you spent.

| You type | It does |
|---|---|
| `/plan-builder` | Asks you about the job and writes the plan |
| `/plan-execute` | Runs the plan, one session after the other, or in parallel |
| `/plan-harden` | Looks for what is wrong with the plan, before any code. [An optional part](#optional-look-for-faults-in-the-plan-first): when you install it, it starts by itself after `/plan-builder`. `--no-harden` skips it |

**What it needs.** Python 3, and Claude Code, [Codex or Antigravity](FIRST-PLAN.md#in-codex-or-antigravity).
`./install-module plan-pipeline` installs it. For reviews
by a second company, you also need [Codex](https://github.com/openai/codex) and
[`gitleaks`](https://github.com/gitleaks/gitleaks), which looks for secrets first. Those reviews send
your change to OpenAI. Without the two tools, such a check waits for you. To use only your tests,
say so when you ask for the plan.

## What a plan is

A plan is a folder in your repo: `_plans/<name>-<date>/`.

| File | For |
|---|---|
| `PLAN.html` | You. One page with each session, its state, its model and what comes next. Open it in a browser |
| `manifest.json` | The runner. The order of the sessions, their class and their checks |
| `sessions/` | The subagents. One prompt for each session |

Each session has one goal, one result and a **class**: `mechanical`, `standard_build`,
`agentic_build`, `deep_reasoning` or `linchpin`. The class says how hard the work is. The
[routing policy](../ARCHITECTURE.md) turns it into a model and an effort level at the
moment the session starts.

## "Done" means checked

A session is not done when its agent says so. It is done when its checks pass. Only small
points of a review can stay open, and they go on a list. A check is one of these:

- **Your tests**, or any command of yours that ends with 0 for a pass.
- **A review by a model** that did not write the code. The review is as deep as the class
  asks for.
- **A review by a second company's model** (Codex), for work where one model can miss its
  own mistake.

When a check fails, the session gets another try with the exact reason. When the same cause
fails twice, the next try gets more effort, then a stronger model. After a fixed number of
tries the run stops and tells you.

**Small open points do not stop every run.** After the last try, a review can still have small
points. With `--auto`, or with the [follow-up ledger](modules/follow-ups.md) module, the run
writes them on a list, names them in the report and goes on. With `--interactive` it
stops. A failed test, a security point or a possible loss of data always stops the run.

## Where it stops for you

| Moment | `/plan-execute <plan>` | With `--auto` |
|---|---|---|
| A question that the plan has for you | Stops | Stops |
| Tests still fail, or a serious review point is open | Stops | Stops |
| Only small review points are open after the last try | Stops. With the follow-up ledger: lists them, goes on | Lists them, goes on |
| A session only asks you to look at its result | Stops | Tells you, goes on |
| A session finds that the plan is wrong | Stops | Stops |
| Push, pull request and merge | Asks you. A push that is a step of the plan does not ask again: you approve it in the draft | Does it alone, when your tests and your CI are green |

Add `--no-auto-land` to `--auto` to keep the merge for yourself.

## How it protects your repo

- **Your branch stays clean.** A plan works on its own branch, in its own folder (a git
  worktree). Sessions that touch different files can run at the same time.
- **What merges is what was checked.** At the end, the runner joins your newest main branch
  with the plan and runs the checks again on that exact result.
- **You can stop at any time.** The state is in files, not in the chat. Type
  `/plan-execute <plan>` again to continue.
- **One runner for each plan.** A lock stops a second session from running the same plan.

At the end, the run saves what it learned to the memory of the project. `/plan-harden`
reads it for the next plan.

## Optional: look for faults in the plan first

A mistake in a plan costs more than a mistake in code, because each later session builds on
it. `/plan-harden` looks for missing requirements, risks and wrong assumptions: it researches,
asks you hard questions, and gets a review from two models. Then it corrects the plan once.

It is an optional part, because it brings two more modules with it:

```bash
./install-module --with-optional plan-pipeline
./install-module grilling adversarial-review
```

With these installed, it starts by itself after `/plan-builder`:

| The plan | You get |
|---|---|
| Changes code, has a risk, or has three sessions or more | The full version: 30 to 80 minutes |
| Only documents, one or two sessions | The quick version |
| You typed `--no-harden` | None |

Without them, type `--no-harden` when you build a plan.

## Commands

| Command | Use it to |
|---|---|
| `/plan-builder <the job>` | Build a plan. `--no-harden` skips the hardening |
| `/plan-harden <plan>` | Harden a plan again, for example after you changed it |
| `/plan-execute <plan>` | Run or continue a plan |
| `/plan-execute <plan> --auto` | Run and merge without you, except for real questions |
| `/plan-execute <plan> --interactive` | Stop also for small open points and small choices |
| `/plan-execute <plan> --status` | See the state, start nothing |
| `/plan-execute <plan> --session s03` | Run one session |
| `/plan-execute <plan> --clear-halt` | Clear a stop, once you repaired the cause. Then type `/plan-execute <plan>` again |

In place of `<plan>` you type the folder, for example
`_plans/discount-codes-at-checkout-2026-12-30`.

A plan can also run from Codex. The [card of the module](modules/plan-pipeline.md) says how, and
lists every file and setting.

Next: [your first plan](FIRST-PLAN.md) · [all your plans in one order](modules/plans-tidy.md) ·
[watch plans on a page](modules/run-board.md)
