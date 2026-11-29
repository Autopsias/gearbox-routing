# Rust migration review (`/rust-migration-review`)

Decides whether a repository, or parts of it, should move to Rust. It names
which code units to port first and which to keep, compares cheaper
alternatives, and scores the benefit, feasibility, risk and effort of each
option. It does not edit the target repository or write the port.

| | |
|---|---|
| **Status** | Optional · stable — the scanner has its own tests |
| **Platform** | Any with `python3` and `git`. The scanner uses the Python standard library only. |
| **Needs** | `install.sh` installs it alongside the routing skills into `<target-home>/skills/rust-migration-review/`. Optional: a web search MCP server (Exa) for case studies, and `cargo` for a trial port. |

## What you get

- `claude/skills/rust-migration-review/SKILL.md` — the eight-step review workflow.
- `claude/skills/rust-migration-review/references/` — the scoring rubric and published migration evidence.
- `claude/skills/rust-migration-review/scripts/rust_inventory.py` — read-only scanner: lines per code unit, churn, dependencies and signals.
- `claude/skills/rust-migration-review/scripts/test_rust_inventory.py` — unit tests for the scanner.

## Install

`install.sh` installs `rust-migration-review` automatically with the routing framework ([`INSTALL.md`](../INSTALL.md)). To copy it by hand into Claude Code, Codex, or Antigravity:

```bash
mkdir -p ~/.claude/skills
cp -R claude/skills/rust-migration-review ~/.claude/skills/
```

## Check it works

```bash
python3 ~/.claude/skills/rust-migration-review/scripts/rust_inventory.py . --format markdown
```

It prints a Markdown inventory of the current repo. Then type `/rust-migration-review` in a git repo.

## Remove

```bash
rm -r ~/.claude/skills/rust-migration-review
```

## Cautions

- On a repository you own or asked it to review, it runs fast read-only commands such as tests and benchmarks. On a third-party checkout it stays static unless you approve commands.
- The optional trial port runs only in a scratch folder, and only after you say yes.
