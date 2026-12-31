# Your first plan

A plan splits a large job into sessions. Each session gets a fresh agent, the model it
needs, and a check that it must pass. This page follows one plan from the request to the merge.

The example is a small shop. We wrote the example code and added one fault. Gearbox ran the checks
shown below.

**Use a plan** when a job has more than about 6 separate pieces. For a smaller job, a normal
chat is faster.

| | |
|---|---|
| **Needs** | Claude Code, [Codex or Antigravity](#in-codex-or-antigravity), Python 3, a git repo, and a test command that works. Only for reviews by a second model: Codex and `gitleaks` |
| **You give** | One answer to the draft, one for each question in the plan, and a decision about the merge |
| **Time** | About 10 minutes to build the plan. The sessions then take from minutes to hours, as the job needs |
| **Cost** | Each session is one agent run, and so is each review. Small sessions use a cheap model |

## 1. Install the plan tools and name your tests

In your copy of Gearbox ([how to get it](GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module plan-pipeline
```

Start a new session of your agent in **your** repo. This page shows Claude Code.

Name your test command in `.claude/eval-gates.json` of that repo, and commit the file to your
main branch. Each session must pass it. This is the file for Python with `pytest`. Put your own
command in `argv`, one word for each part. `timeout` is the longest time in seconds:

```json
{"tests": {"kind": "argv", "argv": ["pytest", "-q"], "timeout": 120}}
```

## 2. Ask for a plan

Say what you want, in your own words:

```text
/plan-builder --no-harden
Let customers use a discount code at
checkout. Finance must be able to see
and stop a code.
Use only my tests as the check.
```

By default, a session that writes code also gets a review by a second model. That review sends
your change to OpenAI, through Codex. The last line of the request switches it off, so this
example needs only your tests. Without that line and without Codex, the review waits for you.
[What goes to other companies](PRIVACY.md)

Your agent reads the repo, tries the uncertain parts, and shows you a draft with its own
proposals. Answer once: what is wrong, what is missing.

`--no-harden` skips the deep review of the plan. That review takes 30 to 80 minutes, needs
[more modules](PLAN-FRAMEWORK.md#optional-look-for-faults-in-the-plan-first), and is worth it for risky
work. See [How plans work](PLAN-FRAMEWORK.md#optional-look-for-faults-in-the-plan-first).

You get a folder:

```text
_plans/discount-codes-at-checkout-2026-12-30/
  PLAN.html        the page for you
  manifest.json    the order of the sessions
  sessions/        one prompt for each session
```

## 3. Read the page

Open `PLAN.html` in a browser, and look at the section **Session plan**:

- **The results.** Each session says what you have at its end. Can you check that result?
- **The questions for you.** A session that waits for you has the mark “human checkpoint”. Is
  there one before each step with no undo?

Then ask your agent: “Which check does each session have?” A session that writes code must name
your tests. To change the plan, tell your agent what to change.

## 4. Run the plan

```text
/plan-execute _plans/discount-codes-at-checkout-2026-12-30
```

Each session starts with its model:

```text
route: s01 agentic_build -> sonnet@high
```

This means: session 1 is work in several files, so it gets Claude Sonnet with high effort.

The work happens on a branch of its own, in a folder of its own. Your checkout stays free.
Sessions that touch different files run at the same time.

The page `PLAN.html` follows the run. Leave it open.

## 5. Watch a check refuse “done”

In the example, the first session says that the discount rules are done. They hold the fault
that we put there, and the test finds it:

```text
    def test_total_is_never_negative():
>       assert apply("GIFT20", CODES, 500, DAY) == (0, None)
E       assert (-1500, None) == (0, None)

1 failed, 8 passed
```

The test counts in cents. A gift code of 20 euros made the total of a 5 euro basket −15 euros,
and it must be 0. So the runner did not count the session as done. It sent the work back with
the output of the test, and the next try passed. Then two sessions started at the same time.

You do nothing in this step. A session gets two more tries. When they fail too, the run stops
and tells you why.

## 6. Answer the question

Three of the five sessions are done. Session 4 has a question before customers see the change. The
page shows the state of the plan. **You give the answer in the chat, not on this page:**

<p align="center">
  <picture>
    <source media="(max-width: 500px) and (prefers-color-scheme: dark)" srcset="assets/plan-dashboard-small-dark.png">
    <source media="(max-width: 500px)" srcset="assets/plan-dashboard-small-light.png">
    <source media="(prefers-color-scheme: dark)" srcset="assets/plan-dashboard-dark.png">
    <img alt="The page of the example plan. Three of five sessions are done. Session 4, Switch on for customers, is next and waits for a person." src="assets/plan-dashboard-light.png" width="840">
  </picture>
</p>

In the chat you see the question:

```text
Turn on discount codes for all customers now?
  1  Yes, for all customers
  2  For staff only, for one week
  3  Keep them off
```

The run waits. Write your answer in the chat, and the run continues with your words in the next
prompt.

## 7. Decide about the merge

When all sessions are done, the run brings in the newest state of your main branch and
runs every check again on the result. Then it asks if it may merge.

- **You say yes:** it pushes the result and merges it.
- **You say no:** nothing is merged. The branch of the plan stays, so you can look at it.

A plan can have a step of its own that pushes. You see it in the draft, and it does not ask again.

With `--auto` you approve the merge in advance: the plan merges alone when your tests and your CI
pass. The questions of the plan still wait for you. Start without `--auto`, and use it when you
trust your tests. [Every way to run a plan](PLAN-FRAMEWORK.md#where-it-stops-for-you)

## When it stops

| You see | It means | Do this |
|---|---|---|
| A question with options | The plan needs your decision | Answer in the chat |
| `blocked` or `halted` | A session cannot continue, or it failed its last try | Read the reason. Repair the cause, or say what to change. Then type `/plan-execute <plan> --clear-halt`, and `/plan-execute <plan>` again |
| Nothing happens | Usually a long session is at work | Type `/plan-execute <plan> --status`. It shows which session runs, or why the plan waits |

You can close your agent at any time. Type `/plan-execute <plan>` again and the run
continues from the plan's own record. A session that was at work starts again.

## In Codex or Antigravity

The plan, its page and its checks are the same. These steps are different:

| | Codex | Antigravity |
|---|---|---|
| **Install** | `./install-module --agent codex plan-pipeline` | `./install-module --agent antigravity plan-pipeline` |
| **Build the plan** | `$plan-builder` | `/plan-builder` |
| **Run it** | `$plan-execute <plan>` | `/plan-execute <plan>` |
| **Models** | OpenAI | Google |
| **Also needed** | `gitleaks`, and a repo with no secret and no `.env` file | |

**Codex must run without its sandbox for `$plan-execute`**, because each session of the plan starts
one more Codex, and the sandbox blocks that. Without the sandbox, every command of that Codex can
change files anywhere on your computer. So use it only in a repo that you trust:

```bash
codex --sandbox danger-full-access -C <your repo>
```

You can start a plan in one agent and go on in another one. Let the running session finish first.

## Next

- [How plans work](PLAN-FRAMEWORK.md): the ideas, the reviews and the costs.
- [The plan module](modules/plan-pipeline.md): every file, setting and limit.
- [Run Board](modules/run-board.md): one page for all your plans and open questions.
