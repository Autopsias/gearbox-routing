# How plans work

A large job goes wrong in one long chat. The context fills up, the agent loses track, and
"done" means only that the agent says so. A plan solves this: it splits the job into
**sessions**, runs each one in a fresh subagent on the right model, and checks the result
before it counts.

New here? [Your first plan](FIRST-PLAN.md) takes you through one from start to finish. This
page explains the parts.

| You type | It does |
|---|---|
| `/plan-builder` | Asks you about the job and writes the plan |
| `/plan-harden` | Looks for what is wrong with the plan, before any code |
| `/plan-execute` | Runs the plan, one session after the other, or in parallel |

```mermaid
flowchart LR
    A["Your job,<br/>in plain words"] --> B["Build<br/>the plan"]
    B --> C["Harden it"]
    C --> D["Run a session<br/>in a subagent"]
    D --> E{"Checks<br/>pass?"}
    E -- "no: try again<br/>with the reason" --> D
    E -- "yes: next session" --> D
    E -- "all done" --> F["Join with your<br/>main branch,<br/>check again"]
    F --> G["Merge"]
```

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

## Harden it first

A mistake in a plan costs more than a mistake in code, because each later session builds on
it. `/plan-harden` attacks the plan: it researches, asks you hard questions, gets a review
from two models, and imagines how the plan fails. Then it corrects the plan once.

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

## "Done" means checked

A session is not done when its agent says so. It is done when its checks pass. A check is
one of these:

- **Your tests**, or any command of yours that ends with 0 for a pass.
- **A review by a model** that did not write the code. The review is as deep as the class
  asks for.
- **A review by a second company's model** (Codex), for work where one model can miss its
  own mistake.

When a check fails, the session gets another try with the exact reason. When the same cause
fails twice, the next try gets more effort, then a stronger model. After a fixed number of
tries the run stops and tells you.

One exception saves you a stop. When only a model review still objects after the last try,
and every open point is small, the run can go on. It writes each open point on a list and
names it in the report. This happens with `--auto`, or when you installed the
[follow-up ledger](modules/follow-ups.md). `--interactive` turns it off. A failed test, a
security point or a possible loss of data always stops the run.

## Where it stops for you

| Moment | `/plan-execute <plan>` | With `--auto` |
|---|---|---|
| A question that the plan has for you | Stops | Stops |
| Tests still fail, or a serious review point is open | Stops | Stops |
| Only small review points are open after the last try | Stops. With the follow-up ledger: lists them, goes on | Lists them, goes on |
| A session only asks you to look at its result | Stops | Tells you, goes on |
| A session finds that the plan is wrong | Stops | Stops |
| Push, pull request and merge | Asks you | Does it alone, when your tests and your CI are green |

Add `--no-auto-land` to `--auto` to keep the merge for yourself. A plan can also have its own
push step, and that step does not ask again. The draft shows it before you say yes.

## Safe by design

- **Your branch stays clean.** A plan works on its own branch, in its own folder (a git
  worktree). Sessions that touch different files can run at the same time.
- **What merges is what was checked.** At the end, the runner joins your newest main branch
  with the plan and runs the checks again on that exact result.
- **You can stop at any time.** The state is in files, not in the chat. Type
  `/plan-execute <plan>` again to continue.
- **One runner for each plan.** A lock stops a second session from running the same plan.

At the end, the run saves what it learned to the memory of the project. `/plan-harden`
reads it for the next plan.

## Commands

| Command | Use it to |
|---|---|
| `/plan-builder <the job>` | Build a plan. `--no-harden` skips the hardening |
| `/plan-harden <plan>` | Harden a plan again, for example after you changed it |
| `/plan-execute <plan>` | Run or continue a plan |
| `/plan-execute <plan> --auto` | Run and merge without you, except for real questions |
| `/plan-execute <plan> --status` | See the state, start nothing |
| `/plan-execute <plan> --session s03` | Run one session |
| `/plan-execute <plan> --clear-halt` | Continue after a stop, once you repaired the cause |

In place of `<plan>` you type the folder, for example `_plans/discount-codes-2026-12-30`.

## When not to use a plan

A job with fewer than six steps is faster in one session. Ask Claude directly.

## What it costs

Each session is one subagent run, and each review is one more. Ten sessions with reviews are
a real cost. The routing policy keeps the easy sessions on cheap models, and
[`/cost-audit`](modules/cost-and-usage.md) shows what you spent.

## What it needs

- Claude Code and `python3`. The [card](modules/plan-pipeline.md) has the install command
  and the optional parts.
- For reviews by a second company, the Codex command line and
  [`gitleaks`](https://github.com/gitleaks/gitleaks), which looks for secrets first. Those
  reviews send your change to OpenAI. Without Codex, such a check waits for you. To use only
  your tests, say so when you ask for the plan.
- A plan can also run from Codex. The [card](modules/plan-pipeline.md) says how.

Next: [your first plan](FIRST-PLAN.md) · [all your plans in one order](modules/plans-tidy.md) ·
[watch plans on a page](modules/run-board.md)
