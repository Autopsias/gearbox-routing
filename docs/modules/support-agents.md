# Support agents

Specialist subagents. The test, CI, quality and repo-health commands send work
to them, and you can also ask for one by name ("use the linting-fixer agent").

| | |
|---|---|
| **Status** | Optional · stable |
| **Platform** | Any |
| **Needs** | Some agents name MCP servers in their tool list (see the table). Without the server, the agent still loads, but cannot use those tools. |

## The agents

All files are in `harness/agents/`. Each file sets its own model and effort.

| Agent | What it does | Extra tools |
|---|---|---|
| `linting-fixer` | Fixes ruff, black and isort issues | — |
| `safe-refactor` | Splits a file behind a facade, with tests after each step | — |
| `ci-infrastructure-builder` | Builds GitHub Actions workflows and test configuration | — |
| `digdeep` | Root-cause investigation; reads only, never runs or edits code | Exa, Perplexity, Ref, Semgrep MCP servers |
| `security-scanner` | Scans for vulnerabilities (bandit, semgrep, ESLint) and fixes them | Semgrep MCP server |
| `aws-cost-calculator` | AWS cost scenarios from current prices | Web search; Exa, Perplexity, Ref |
| `aws-service-researcher` | Researches AWS services and architectures | Web search; Exa, Perplexity, Ref, GitHub code search |
| `general-purpose` | Replaces Claude Code's built-in `general-purpose` agent with one that has a fixed effort (medium) | All tools |

Some agents read notes from `harness/agents/references/<agent>/`.

## Install

The following command installs the linting, CI, investigation and review agents.

```bash
mkdir -p ~/.claude/agents
cp harness/agents/{linting-fixer,security-scanner,ci-infrastructure-builder,digdeep}.md ~/.claude/agents/
```

## Check it works

Type `/agents` in Claude Code. The agents you copied are in the list.

## Remove

Delete each agent file and its `references/<agent>/` folder.

## Cautions

- The fixers edit your code.
- **`general-purpose.md` changes every untyped subagent on your machine.**
  Install it only if you want that.
- `digdeep` and the AWS agents can spend money on paid search tools.
