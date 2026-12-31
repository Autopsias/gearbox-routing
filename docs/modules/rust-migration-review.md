# Rust migration review (`/rust-migration-review`)

Tells you if your repo, or parts of it, should move to Rust, and at what cost.
It names what to port first, what to keep and which cheaper fixes win. It does not edit your repo or write the port.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module rust-migration-review
```

| | |
|---|---|
| **Status** | Stable — the scanner has its own tests |
| **Platform** | Any with `python3` and `git`. The scanner uses the Python standard library only. |
| **Needs** | Nothing. Optional: a web search MCP server (Exa) for case studies, and `cargo` for a trial port. |

## Use it

| You say | What happens |
|---|---|
| `/rust-migration-review` | It reviews the current repo. If you gave no reason for Rust, it asks one question. |
| "which parts of this codebase would benefit from Rust" | The same review, with a row for each code unit. |
| "what would a Rust rewrite cost" | The same review. Effort is a range of engineer-weeks with its assumptions. |

The report starts with the answer. Then it gives a scorecard with a verdict for each unit:
`PORT FIRST`, `PILOT`, `LATER`, `NEW CODE ONLY`, `ALTERNATIVE` or `KEEP`.
It ends with the risks, a decision card with at most three options and what it could not check.

## Cautions

- **On a repo that you own or asked it to review, it runs quick commands** such as tests and benchmarks.
  On another person's repo it only reads, unless you approve a command.
- **The optional trial port needs your yes.** It runs only in a scratch folder outside the repo.

## Install

`./install-module rust-migration-review` does the whole install. `install.sh` also installs it with the routing
framework ([install](../INSTALL.md)), into `<target-home>/skills/rust-migration-review/`. That works for Claude Code,
Codex and Antigravity. Without `--target-home`, `install.sh` writes to a new scratch folder.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R claude/skills/rust-migration-review ~/.claude/skills/
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/rust-migration-review/scripts/rust_inventory.py . --format markdown
```

It prints an inventory of the current repo. Then type `/rust-migration-review` in a git repo.

## Remove

```bash
rm -r ~/.claude/skills/rust-migration-review
```

## Files

- `claude/skills/rust-migration-review/SKILL.md`: the eight-step review.
- `claude/skills/rust-migration-review/references/`: the scoring rules and published migration evidence.
- `claude/skills/rust-migration-review/scripts/rust_inventory.py`: a read-only scanner for lines per code unit,
  change history, dependencies and signals.
- `claude/skills/rust-migration-review/scripts/test_rust_inventory.py`: tests for the scanner.
