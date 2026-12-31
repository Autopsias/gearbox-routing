# Engineering skills (`/tdd`, `/improve-codebase-architecture`, `/mcp-review`, `/setup-matt-pocock-skills`)

Helps you build with tests first, improve the structure of a repo and review its MCP server, with four skills.
Three are adapted from Matt Pocock's public skills. MCP means Model Context Protocol.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module engineering-skills
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any. `gh` (GitHub) or `glab` (GitLab) for the setup skill's issue-tracker step. |
| **Needs** | `/improve-codebase-architecture` links to two templates in [grilling](grilling.md) (`grill-with-docs`). |

## Use it

| You say | What happens |
|---|---|
| "build this feature with TDD" or `/tdd` | Your agent agrees with you which behaviours to test. Then it writes one failing test, the code, and the next test. |
| `/improve-codebase-architecture` | You get a numbered list of refactors that hide more behind smaller interfaces. You pick one and discuss it. |
| `/mcp-review` | You get a report on the MCP part of the repo: what to change first, with evidence. It changes no code. |
| `/mcp-review design our first read-only catalog tool` | It designs one first tool: inputs, output, failure and permissions. |
| `/setup-matt-pocock-skills` | It asks about your issue tracker, labels and docs, shows drafts and writes the settings. Only you can start it. |

## Cautions

- **`/setup-matt-pocock-skills` writes files in your repo** after you confirm the drafts. Its issue-tracker and
  label sections also serve skills (`to-issues`, `triage` and others) that are not in this repo.
- **`/improve-codebase-architecture` can write `CONTEXT.md`** and offer a decision record (ADR) in your repo.
  It does not edit source code.
- **`/mcp-review` searches the web** (with Exa) unless you say not to. It keeps private terms out of the searches.

## Install

`./install-module engineering-skills` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/tdd harness/skills/improve-codebase-architecture harness/skills/setup-matt-pocock-skills \
   harness/skills/mcp-review ~/.claude/skills/
```

</details>

## Check it works

Say "build <a small feature> with TDD". Your agent asks which behaviours to test
before it writes code, then writes one failing test.

## Remove

```bash
rm -r ~/.claude/skills/tdd ~/.claude/skills/improve-codebase-architecture \
    ~/.claude/skills/setup-matt-pocock-skills ~/.claude/skills/mcp-review
```

## Files

- `harness/skills/tdd/`: the loop, with notes on interfaces, mocks, deep modules and refactoring.
- `harness/skills/improve-codebase-architecture/`: the process and its glossary (`DEEPENING.md`, `INTERFACE-DESIGN.md`, `LANGUAGE.md`).
- `harness/skills/mcp-review/`: the review steps, a research method and a script that lists the MCP parts of a repo.
- `harness/skills/setup-matt-pocock-skills/`: writes `docs/agents/` and an `## Agent skills` block in your
  repo's `AGENTS.md` or `CLAUDE.md`.
