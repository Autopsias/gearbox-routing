# Flake detective (`/flake-detective`)

Proves with a measured failure rate that a pytest test is flaky, finds the cause and suggests a fix.
A flaky test passes and fails on the same code.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module flake-detective
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Pytest projects. Docker is optional (CPU-limit simulation). |
| **Needs** | `pytest`, and `pytest-xdist` and [govrun](govrun.md) for the parallel steps |

## Use it

| You say | What happens |
|---|---|
| "this test passes locally and fails in CI" | It reruns the test, changes one thing at a time and names the cause. |
| "this test is flaky, a rerun made it pass" | The same. You get the failure rate, the cause and a suggested fix. |

It sorts causes into six types: shared fixture state, shared resources, test order, patches that leak,
differences in CI and asyncio. A single failure, or a test that never passes, is not a flake.
It sends that to `/diagnose` ([investigation](investigation.md)).

To rerun one test yourself, for example 22 times, each in a new pytest process:

```bash
bash ~/.claude/skills/flake-detective/scripts/flake-rerun.sh -- tests/test_x.py 22
```

The result ends with a verdict such as `flaky`, `deterministic-pass` or `deterministic-fail`.

## Cautions

- **It runs your tests many times**, by default up to 5 minutes per test.
- **A suggested fix can change fixtures or test order.** Review it before you accept.
- **Its fallback steps can use Docker or ask CI to rerun.** The CI way needs a temporary commit that you push.
- **It adds a line to `.claude/flake-detective.log`** in a repo that has a `.claude/` folder.

## Install

`./install-module flake-detective` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/flake-detective ~/.claude/skills/
chmod +x ~/.claude/skills/flake-detective/scripts/flake-rerun.sh
```

</details>

## Check it works

```bash
bash ~/.claude/skills/flake-detective/scripts/flake-rerun.sh --help
```

Then say "this test passes locally and fails in CI".

## Remove

```bash
rm -r ~/.claude/skills/flake-detective
```

## Files

- `harness/skills/flake-detective/SKILL.md`: the first test of "is it a flake" and the hand-off to other skills.
- `playbook.md`, `taxonomy.md`, `fix-patterns.md`: the steps, the six causes and the fixes.
- `scripts/flake-rerun.sh`: reruns one test and gives a verdict.
