# Investigation (`/blindspot`, `/diagnose`)

Shows you the traps in unfamiliar code before you edit it, and takes a hard bug to a fix with a regression test. `/blindspot` does the first job and `/diagnose` the second.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module investigation
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any |
| **Needs** | `git` for `/blindspot`. `/diagnose --deep` also needs the `digdeep` subagent. |

## Use it

| You say | What happens |
|---|---|
| `/blindspot src/billing/` or "I've never touched this module" | Your agent scans the git history and the code. You get one HTML report with a card for each finding and one improved prompt to copy. |
| "debug this" or `/diagnose` and the symptom | Your agent builds a repeatable failure first. It shows you 3 to 5 ranked causes, tests them, fixes the bug and adds a regression test where the code allows one. |
| `/diagnose --deep` | The read-only `digdeep` subagent looks for the root cause of a bug that is mysterious or keeps coming back. |

Each `/blindspot` finding has one label: Landmine, Convention, History or Missing concept. Without a way to show HTML, the report is Markdown.

## Cautions

- **`/diagnose` edits your code.** It adds debug logs, a fix and a test. It removes the debug logs at the end.
- **`/diagnose --deep` can send search queries to outside services.** `digdeep` uses the Exa, Perplexity and Ref MCP servers when you have them.
- **`/blindspot` changes nothing in your repo.** It only writes one report.

## Install

`./install-module investigation` does the whole install. Add `--with-optional` to install `/ontology` and `/state-machine-audit` too.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/agents
cp -R harness/skills/blindspot harness/skills/diagnose ~/.claude/skills/
cp harness/agents/digdeep.md ~/.claude/agents/     # only for /diagnose --deep
```

### Optional domain checks

`/ontology` records a project's domain rules. `/state-machine-audit` checks which states the code uses and compares them with the rules. Use Python 3.11 or later. This step does not enable a write hook or change a project contract.

```bash optional
mkdir -p ~/.claude/lib ~/.claude/docs ~/.claude/scripts
cp -R harness/skills/ontology harness/skills/state-machine-audit ~/.claude/skills/
cp -R harness/lib/ontology ~/.claude/lib/
cp harness/docs/domain-contract-schema.md ~/.claude/docs/
cp harness/scripts/ontology_cli.py harness/scripts/ontology_discover.py ~/.claude/scripts/
```

</details>

## Check it works

In a git repo, type `/blindspot src/` (any folder). You get a report with labelled findings that name files and commits.

## Remove

```bash
rm -r ~/.claude/skills/blindspot ~/.claude/skills/diagnose
rm ~/.claude/agents/digdeep.md
```

If you installed the optional checks, keep the shared library while another module uses it.

## Files

- `harness/skills/blindspot/`: the scan of git history and code.
- `harness/skills/diagnose/`: the debug loop. `scripts/hitl-loop.template.sh` is a template for a failure that needs some steps by hand.
- `harness/agents/digdeep.md`: the root-cause subagent. It runs on `opus`.
- Optional: `/ontology` records the domain rules of a project. `/state-machine-audit` finds the states that your code uses without naming them.
