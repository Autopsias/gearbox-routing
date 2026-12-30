# 0003 — Alert diagnosis agent: what one run costs, and how it is billed

- Status: accepted. The daily cap is in the last section, which `diagnose_ledger.read_cap()` reads.

## Context

The monitor raises alerts in `~/.gearbox-state/fleet/snapshot.json`. `fleet diagnose` starts one headless
Claude Code run for an alert. The run reads the repository and writes a likely cause with a proposed
repair. It changes nothing.

## Decision

- Each run uses Sonnet with `Read`, `Grep` and `Glob` only, at most 12 turns, at most $1.00 and at
  most 300 seconds. `scripts/fleet/diagnose_lockdown.py` holds the exact command.
- The run loads no settings, hooks, plugins or MCP servers of the repository that it reads
  (`--safe-mode`, `--setting-sources ""`, an empty MCP file).
- Text from the repository goes into the prompt as data, never as an instruction.
- The run uses the login of your interactive session, so it draws from your subscription's usage
  limits, unless an API key is set. `--bare` would read an API key only, so the command does not use it.

## Measured

One run took 48 seconds, used 8 of the 12 turns and had a list price of $0.23. Measure your own first
run before you schedule the job.

## Owner decision

The cap limits how many runs start in one day. Change the number here.

cap: 3
