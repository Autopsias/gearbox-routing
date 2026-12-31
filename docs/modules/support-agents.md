# Support agents

Adds specialist subagents that fix lint and security problems, build CI, find root causes
and research AWS. The fixers edit your code. The research agents send your questions to
outside search services, which can cost money.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module support-agents
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any |
| **Needs** | Some agents use MCP servers (see [The agents](#the-agents)). Without the server, the agent still loads, but cannot use those tools. |

## Use it

The test, CI, quality and repo-health commands send work to these agents. You can also
ask for one by name.

| You say | What happens |
|---|---|
| "use the linting-fixer agent" | Fixes ruff, mypy, black and isort errors, then checks again |
| "scan this for security vulnerabilities" | `security-scanner` scans, fixes and validates the fix |
| "find the root cause of this failure" | `digdeep` reports findings and recommendations. It changes nothing |
| "research AWS options for this queue" | `aws-service-researcher` returns recommendations with reasons |

## The agents

All files are in `harness/agents/`. Each file sets its own effort.

| Agent | What it does | Outside tools |
|---|---|---|
| `linting-fixer` | Fixes lint and format errors | None |
| `security-scanner` | Scans Python and TypeScript with bandit, semgrep and ESLint, and fixes findings | None |
| `ci-infrastructure-builder` | Builds GitHub Actions workflows and test configuration | None |
| `digdeep` | Root-cause analysis. It never runs or edits code | Exa, Perplexity and Ref MCP servers |
| `safe-refactor` | Splits a large file. See [safe refactor](safe-refactor.md) | None |
| `aws-cost-calculator` | AWS cost scenarios from current prices | Web search; Exa, Perplexity, Ref |
| `aws-service-researcher` | Researches AWS services and architectures | Web search; Exa, Perplexity, Ref, GitHub code search |
| `general-purpose` | Replaces the built-in Claude Code agent of that name, with effort set to medium | All tools |

## Cautions

- **The fixers edit your code.** Commit your work first.
- **`general-purpose.md` changes every untyped subagent on your machine.**
  Copy it only if you want that.
- **`digdeep` and the AWS agents can spend money** on paid search tools. Do not give them
  data that must not leave your machine.

## Install

`./install-module support-agents` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/agents
cp harness/agents/{linting-fixer,security-scanner,ci-infrastructure-builder,digdeep}.md ~/.claude/agents/
```

</details>

## Check it works

Type `/agents` in Claude Code. The agents you copied are in the list.

## Remove

Delete each agent file that you copied:

```bash
rm ~/.claude/agents/{linting-fixer,security-scanner,ci-infrastructure-builder,digdeep}.md
```

## Files

The install copies the lint, security review, CI and investigation agents to
`~/.claude/agents/`: `linting-fixer`, `security-scanner`, `ci-infrastructure-builder` and `digdeep`.

To add an AWS agent or `general-purpose`, copy its file from `harness/agents/` to
`~/.claude/agents/`. `safe-refactor` has its [own module](safe-refactor.md).
