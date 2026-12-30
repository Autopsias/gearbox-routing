# Your first plan

A plan splits a large job into sessions. Each session gets a fresh agent, the model it
needs, and a check that it must pass. This page takes you through one, from the request to
the merge. The outputs are from a real run of an example shop.

**Use a plan** when a job has more than about 6 separate pieces. For less, a normal chat
is faster.

| | |
|---|---|
| **You need** | Claude Code, a git repo, and a test command that works. For reviews by a second model: Codex and `gitleaks` |
| **Your time** | One answer to the draft, then one answer for each question in the plan |
| **Its time** | About 10 minutes to build the plan. Then the time of the work |
| **Cost** | Each session is one agent run. Small sessions use a cheap model |

## 1. Install the plan parts

```bash
./install-module plan-pipeline
```

Start a new Claude Code session in **your** repo.

Name your test command in `.claude/eval-gates.json` of that repo, and commit the file to your
main branch. Each session must pass it:

```json
{"tests": {"kind": "argv", "argv": ["pytest", "-q"], "timeout": 120}}
```

## 2. Ask for a plan

Say what you want, in your own words:

```text
/plan-builder --no-harden Let customers use a discount code at checkout.
Finance must be able to see and stop a code.
Use only my tests as the check.
```

The last line matters when you do not have Codex. By default, a session that writes code also
gets a review by a second model, through Codex. Without Codex, that review waits for you.

Claude reads the repo, tries the uncertain parts, and shows you a draft with its own
proposals. Answer once: what is wrong, what is missing.

`--no-harden` skips the deep review of the plan. That review takes 30 to 80 minutes and is
worth it for risky work. See [the plan framework](PLAN-FRAMEWORK.md#harden-it-first).

You get a folder:

```text
_plans/discount-codes-at-checkout-2026-12-30/
  PLAN.html        the page for you
  manifest.json    the order of the sessions
  sessions/        one prompt for each session
```

## 3. Read the page

Open `PLAN.html` in a browser.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/plan-dashboard-dark.png">
    <img alt="The page of an example plan: 33 percent of the items are done, session 2 is next, and three steps show where the plan is." src="assets/plan-dashboard-light.png" width="880">
  </picture>
</p>

Look at three things:

- **The sessions.** Does each one have a result that you can check?
- **The questions for you.** Is there one before each step with no undo?
- **The checks.** Does each session that writes code name your tests?

To change the plan, tell Claude what to change.

## 4. Run it

```text
/plan-execute _plans/discount-codes-at-checkout-2026-12-30
```

Each session starts with its model:

```text
route: s01 agentic_build -> sonnet@high
```

The work happens on a branch of its own, in a folder of its own. Your checkout stays free.
Sessions that touch different files run at the same time.

## 5. Watch a check refuse “done”

In the example, the first session wrote the discount rules and said that it was done. The
test did not agree:

```text
    def test_total_is_never_negative():
>       assert apply("GIFT20", CODES, 500, DAY) == (0, None)
E       assert (-1500, None) == (0, None)

1 failed, 8 passed
```

A gift code of 20 made the total of a 5 euro basket negative. The runner did not count the
session as done. It gave the agent the test output and one more try:

```text
"action": "rework", "attempt": 1, "max_rework": 2
```

The second try passed. The two next sessions started at the same time.

You do nothing in this step. When the tests also fail on the last try, the run stops and
tells you why.

## 6. Answer the question

The plan has one question, before customers see the change:

```text
Customers see this change.
Turn on discount codes for all customers now?
  1. Yes, turn them on for all customers
  2. Turn them on for staff only for one week
  3. Keep them off
```

The run waits. Nothing guesses the answer for you. Write your answer in the chat, and the
run continues with your words in the next prompt.

## 7. Merge

When all sessions are done, the run brings in the newest state of your main branch and
runs every check again on the result. Then it asks:

- **You say yes:** it pushes and merges.
- **You say no:** the branch stays, and nothing else changes.

With `--auto` you give this yes in advance:

| Command | Questions in the plan | The merge |
|---|---|---|
| `/plan-execute <plan>` | stop and wait for you | waits for your yes |
| `/plan-execute <plan> --auto` | stop and wait for you | happens alone when your tests and your CI pass |
| `/plan-execute <plan> --auto --no-auto-land` | stop and wait for you | waits for your yes |

Start without `--auto`. Use it when you trust your tests.

## When it stops

| You see | It means | Do this |
|---|---|---|
| A question with options | The plan needs your decision | Answer in the chat |
| `blocked` | A session cannot continue | Read the reason, then repair the cause or change the session |
| `halted` | A session failed its last try | Say what to change. Your words go into the next try |
| Nothing happens | A long session is at work | `/plan-execute <plan> --status` |

You can close Claude Code at any time. Type `/plan-execute <plan>` again and the run
continues from the plan's own record. A session that was at work starts again.

## Next

- [How plans work](PLAN-FRAMEWORK.md): the ideas, the reviews and the costs.
- [The plan module](modules/plan-pipeline.md): every file, setting and limit.
- [Run Board](modules/run-board.md): one page for all your plans and open questions.
