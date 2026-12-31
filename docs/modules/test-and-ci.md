# Test and CI commands (`/test-orchestrate`, `/ci-orchestrate`, `/commit-orchestrate`, `/ship-tail`, `/coverage`, `/create-test-plan`, `/ci-speed`)

Fixes failing tests and red CI with parallel subagents, and takes your branch to a pull
request with green CI. These commands edit code, commit and push. `/ship-tail` also merges
the pull request when every check is green.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module test-and-ci
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any `git` repo. Written for Python (pytest, ruff, mypy); covers vitest and Playwright too. |
| **Needs** | The fixer subagents in [support agents](support-agents.md). `gh` (signed in) for CI and pull requests. `/ship-tail` also needs `/pr` and the merge script from [general commands](general-commands.md). |

## Use it

| You want to … | Type |
|---|---|
| Fix failing tests | `/test-orchestrate` |
| Fix a red CI run | `/ci-orchestrate` |
| Check and commit your changes | `/commit-orchestrate` |
| Go from passing tests to a merged pull request | `/ship-tail` |
| Find and close coverage gaps | `/coverage` |
| Write a test plan | `/create-test-plan epic-3` |
| Make CI faster | `/ci-speed` |

You can also say "fix tests", "CI is failing", "commit and push", "ship it",
"check coverage" or "create test plan". `/ci-speed` starts only when you type it.

What comes back:

- **`/test-orchestrate` and `/ci-orchestrate`** group the failures and send one subagent
  to each group. They report `PASS`, `CONCERNS` or `FAIL`. Add `--strategic` for a
  root-cause analysis.
- **`/commit-orchestrate`** runs ruff, mypy and pytest, fixes what it can and writes the
  commit. Add `--push-after` to push.
- **`/ship-tail`** fixes tests, commits, opens a pull request and fixes CI, at most 3
  cycles. It stops if you have uncommitted changes. Then commit them first, or add
  `--skip-tests`. `--no-ci` stops after the pull request, without a merge.
- **`/coverage`** ranks the gaps by risk. `/coverage improve` and `/coverage generate`
  write tests.
- **`/create-test-plan`** writes a test plan file. It replaces an existing plan only with
  `--overwrite`.
- **`/ci-speed`** measures 30 days of CI runs and opens one pull request for each
  improvement. It asks before it merges any. `--measure-only` stops after the report.

To see the `/ship-tail` stages without running them:

```text
/ship-tail --dry-run
```

## Cautions

- **`/ship-tail` merges your pull request.** It merges only when every check is green.
  Use `--no-ci` to merge by yourself.
- **A fix or a commit can end in a pull request.** `/test-orchestrate` goes on to
  `/commit-orchestrate` when all tests pass after its fixes. On a feature branch,
  `/commit-orchestrate` then goes on to open a pull request. Add `--no-chain` to stop.
- **`/commit-orchestrate` can stage every changed file** (`git add -A`). Check your
  working tree first.
- **It never skips your git hooks.** It has no flag to skip them.

## Install

`./install-module test-and-ci` does the whole install. Then install the
[support agents](support-agents.md).

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/skills
cp -R harness/skills/ci-speed ~/.claude/skills/
cp -n harness/skills/ci-speed/references/repos.example.md ~/.claude/skills/ci-speed/references/repos.md
cp harness/commands/{test-orchestrate,ci-orchestrate,commit-orchestrate,ship-tail,coverage,create-test-plan}.md ~/.claude/commands/
cp -R harness/references/{test-orchestrate,ci-orchestrate,commit-orchestrate,ship-tail,coverage,create-test-plan,shared,lib} ~/.claude/references/
```

</details>

## Check it works

Type `/ship-tail --dry-run` on a clean branch. It prints the stages it would
run and runs none of them.

## Remove

```bash
rm ~/.claude/commands/{test-orchestrate,ci-orchestrate,commit-orchestrate}.md
rm ~/.claude/commands/{ship-tail,coverage,create-test-plan}.md
rm -r ~/.claude/references/{test-orchestrate,ci-orchestrate,commit-orchestrate}
rm -r ~/.claude/references/{ship-tail,coverage,create-test-plan}
rm -r ~/.claude/skills/ci-speed
```

The last line also deletes your `repos.md`. Keep `references/shared` and `references/lib`
if another module uses them.

## Test gates for BMAD projects (`/usertestgates`)

`/usertestgates` finds the next test gate that has not passed, from the gate list in
your project's `docs/epics.md`. It runs the script from `user-testing/scripts/` after
you answer yes. It fits only a BMAD project with that layout. `./install-module` does
not install it. To install it:

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/lib
cp harness/commands/usertestgates.md ~/.claude/commands/
cp -R harness/references/usertestgates ~/.claude/references/
cp harness/lib/testgates_discovery.py ~/.claude/lib/
```

## Files

- `/test-orchestrate`: `harness/commands/test-orchestrate.md`, `harness/references/test-orchestrate/`
- `/ci-orchestrate`: `harness/commands/ci-orchestrate.md`, `harness/references/ci-orchestrate/`
- `/commit-orchestrate`: `harness/commands/commit-orchestrate.md`, `harness/references/commit-orchestrate/`
- `/ship-tail`: `harness/commands/ship-tail.md`, `harness/references/ship-tail/`
- `/coverage`: `harness/commands/coverage.md`, `harness/references/coverage/`
- `/create-test-plan`: `harness/commands/create-test-plan.md`, `harness/references/create-test-plan/`
- `/ci-speed`: `harness/skills/ci-speed/`

Several commands also read `harness/references/shared/` and `harness/references/lib/`.
Put your own repositories and cost limits in `~/.claude/skills/ci-speed/references/repos.md`.
