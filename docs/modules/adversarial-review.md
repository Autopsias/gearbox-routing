# Adversarial review (`/adversarial-review`)

Reviews your code or plan with two models, and sends that code or plan to OpenAI through
Codex. Claude and Codex review it separately, then Claude merges the findings. For a plan,
it also edits the plan to fix them and has Codex check the result.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module adversarial-review
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `bash` and `python3` |
| **Needs** | The Codex CLI (`codex` on your `PATH`), signed in. |

## Use it

| You type | What happens |
|---|---|
| `/adversarial-review` | It picks the target: a plan in the conversation, or else your changes. It shows one merged list of findings and a verdict, `APPROVE` or `NEEDS ATTENTION`. |
| `/adversarial-review focus on the retry logic` | The same, narrowed to your hint. |
| `/adversarial-review --background` | Claude reviews now and Codex runs in the background. |
| `/adversarial-review --synthesize` | It merges the two saved reviews after a background run. It does not edit the plan. |

Each finding names the model that made it, a severity and a confidence.

## What is sent

- **To OpenAI:** the diff or the document under review, and your hint. For changes, this
  includes staged changes and the new files in scope.
- **More than that:** Codex runs in your project folder with a read-only sandbox. It can
  read other files too.
- **Checked first:** only that `codex --version` works. The command does not scan for
  secrets or client names.

**Without Codex,** or when Codex fails, you get the Claude review alone. The report says
so, and no Codex check of the plan runs.

## For a plan

It edits the plan file and marks each change `[HARDENED]`, without asking first. It adds a
`*-REVIEW-LOG.md` file next to the plan. Then Codex checks the fixes, for up to 3 rounds.
If findings stay open after round 3, the report says so.

## Cautions

- **Your code or plan leaves your machine.** Check that your project allows OpenAI to read it.
- **It uses both accounts.** One review is one Claude run and one Codex run. A plan adds
  up to 3 Codex runs.
- **The command names a fixed Codex model.** When your Codex CLI rejects it, update the CLI
  or change the model name in the command file.
- **[Council](council.md) can add a guest model.** This happens only when Claude and Codex
  reach opposite conclusions. Unless `council_auto_policy` in `model-routing.yaml` allows
  it, the command asks you first.

## Install

`./install-module adversarial-review` does the whole install.

Install the Codex CLI if you do not have it. Follow OpenAI's own
[Codex repo](https://github.com/openai/codex).

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/scripts
cp harness/commands/adversarial-review.md ~/.claude/commands/
cp -R harness/references/adversarial-review ~/.claude/references/
cp harness/scripts/codex_supervised.py harness/scripts/codex_watchdog.py ~/.claude/scripts/
```

No `settings.json` change.

</details>

## Check it works

```bash
python3 ~/.claude/scripts/codex_supervised.py --help
codex --version
```

Then, in a repo with a small uncommitted change, type `/adversarial-review`. It names the
target it found, writes two review files (`/tmp/adversarial-review-*-claude.md` and
`-codex.md`) and shows one merged list of findings.

## Remove

```bash
rm ~/.claude/commands/adversarial-review.md
rm -r ~/.claude/references/adversarial-review
rm ~/.claude/scripts/codex_supervised.py ~/.claude/scripts/codex_watchdog.py
```

Keep the two scripts if you use the [plan pipeline](plan-pipeline.md) or
[memo-loop](memo-loop.md). They use them too.

## Files

- `harness/commands/adversarial-review.md`: the command.
- `harness/references/adversarial-review/plan-revision-and-verify-loop.md`: the steps for a plan.
- `harness/scripts/codex_supervised.py`: runs `codex exec` and restarts it when its output stops.
- `harness/scripts/codex_watchdog.py`: checks that a Codex output file still grows. The command does not call it.

`harness/skills/adversarial-review/` is **not** a Claude Code skill. It holds only the
Codex CLI version (`codex/`).
