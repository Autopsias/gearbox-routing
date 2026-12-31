# Code quality (`/code-quality`, `/declutter`)

Finds the Python code that is too large or too complex, and finds code that you can delete.
`/code-quality --fix` sends subagents that edit and split your files. `/declutter` changes no code.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module code-quality
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any. Python repos get the most checks (`ruff` rule C901 for complexity). |
| **Needs** | `python3`, `ruff`. The subagents `safe-refactor` and `linting-fixer`. `/declutter` uses `vulture` (Python) or `knip` / `ts-prune` (JavaScript, TypeScript) through `uv` or `npx`. |

**When to take which.** Take `/code-quality` for file size, function length and complexity.
Take `/declutter` for a deep search for dead code and needless layers, with proof for each finding.
Take [`/repo-health`](repo-health.md) for one review and a score of the whole repo.
Take [`/repo-review`](repo-review.md) for a judgement of how well the repo serves its users.

## Use it

| You say | What happens |
|---|---|
| `/code-quality` | Analysis only. It lists files over 500 lines (800 for tests), functions over 100 lines and complexity over 12. |
| `/code-quality --fix` | Subagents repair the findings in batches, with tests. |
| `/code-quality --adopt` | It records today's debt and adds a CI check that lets debt only go down. |
| `/declutter` | It audits the repo with one subagent per area. You get a one-page report and a card with at most three options. |
| `/declutter --plan` | It asks for your rulings and builds a cleanup plan. This needs the [plan pipeline](plan-pipeline.md). |

## Cautions

- **`--fix` edits and splits your files.** Run it on a clean branch.
- **The remove commands also delete `safe-refactor` and `linting-fixer`.** Keep them if you use
  [safe refactor](safe-refactor.md) or [support agents](support-agents.md).
- **`--generate-baseline` accepts the current debt as the starting point.** Do not run it while someone else
  edits the files.
- **`/declutter` is expensive on a large repo.** It starts one subagent per area. It can publish its report
  as a Claude Artifact, and it saves a note in the project memory.

## Install

`./install-module code-quality` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/commands ~/.claude/references ~/.claude/scripts ~/.claude/agents/references ~/.claude/skills
cp harness/commands/code-quality.md ~/.claude/commands/
cp -R harness/references/code-quality ~/.claude/references/
cp -R harness/scripts/quality ~/.claude/scripts/
cp harness/agents/{safe-refactor,linting-fixer}.md ~/.claude/agents/
cp -R harness/agents/references/safe-refactor ~/.claude/agents/references/
cp -R harness/skills/declutter ~/.claude/skills/
```

</details>

The [safe refactor](safe-refactor.md) card has an optional hook for the same subagent.

## Check it works

```bash
python3 ~/.claude/scripts/quality/check_file_sizes.py --help
```

Then type `/code-quality` in a Python repo. The default is `--check`: analysis only.

## Remove

```bash
rm ~/.claude/commands/code-quality.md
rm -r ~/.claude/references/code-quality ~/.claude/scripts/quality ~/.claude/skills/declutter
rm ~/.claude/agents/{safe-refactor,linting-fixer}.md
rm -r ~/.claude/agents/references/safe-refactor
```

## Files

- `harness/commands/code-quality.md` and `harness/references/code-quality/`: the command and its procedures.
- `harness/scripts/quality/`: the checkers (`check_file_sizes.py`, `check_function_lengths.py`,
  `check_complexity.py`), their shared code, a CI workflow (`quality-ratchet.yml`) and `vendor_quality.py`,
  which copies them into another repo.
- `harness/agents/safe-refactor.md`, `linting-fixer.md` and `harness/agents/references/safe-refactor/`: the fixer subagents.
- `harness/skills/declutter/`: the audit skill.
