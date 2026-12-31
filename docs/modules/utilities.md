# Utility scripts

Shows bloated memory files and failing MCP servers, and copies your Claude rules for Codex.
These are three scripts that you run yourself. Two only report. The Codex one writes a file unless you pass `--check`.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module utilities
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `python3`. `mcp-health.py` needs Python 3.11 or newer. |
| **Needs** | Nothing |

## Use it

- `python3 ~/.claude/scripts/memory_budget.py`: one row for each project's memory: size of `MEMORY.md` in tokens, note count, old notes, notes with no link, broken links. It changes nothing.
- `python3 ~/.claude/scripts/mcp-health.py`: MCP servers with login or quota errors (401, 403, expired token) in the last 3 days. Also package launchers with no fixed version and missing safety flags.
- `python3 harness/scripts/render-codex-instructions.py --repo <folder>`: `codex/global-instructions.md` in that folder, made from its `CLAUDE.md` and `rules/*.md`.

Options:

- `memory_budget.py`: `--root` (default `~/.claude/projects`), `--age-days` (default 90).
- `mcp-health.py`: `--days`, `--json`, `--pin-only` (check the launchers only, read no session records).
- `render-codex-instructions.py`: `--check` reports an old result and writes nothing.

The first line of an `mcp-health.py` report looks like this:

```text
MCP health probe — 4 configured server(s), 1 unpinned launcher(s), 0 missing-flag server(s),
  3-day transcript lookback
```

## Cautions

- **`mcp-health.py` shows short parts of your session records.** Do not paste its output where others can see it.
- **The error search is approximate.** It matches text such as `401` near an MCP call, so check the shown line before you act.

## Install

`./install-module utilities` does the whole install.

`render-codex-instructions.py` expects a folder with `CLAUDE.md` and `rules/`. Run it from this repo with `--repo`.
It does not create `AGENTS.md`: link `~/.codex/AGENTS.md` to the result yourself.
Text between `<!-- claude-only -->` and `<!-- /claude-only -->` stays out.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts
cp harness/scripts/memory_budget.py harness/scripts/mcp-health.py harness/scripts/mcp-health.md ~/.claude/scripts/
```

</details>

## Check it works

```bash
python3 ~/.claude/scripts/memory_budget.py
python3 ~/.claude/scripts/mcp-health.py --days 3
```

## Remove

```bash
rm ~/.claude/scripts/{memory_budget.py,mcp-health.py,mcp-health.md}
```

## Files

- `harness/scripts/memory_budget.py`
- `harness/scripts/mcp-health.py`, with its note `mcp-health.md`
- `harness/scripts/render-codex-instructions.py` (the installer does not copy it)
