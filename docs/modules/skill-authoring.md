# Skill authoring (`/write-a-skill`, `/mods`, `/codex-skill-sync`)

Helps you write a skill that scores well on a quality checklist, make a mod for Claude Code, and copy your skills to OpenAI Codex.
A skill is a folder of instructions that Claude loads when a task needs it.
A mod is a plugin with TypeScript event handlers that runs inside Claude Code.
`/codex-skill-sync --apply` can delete old copies that it made.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module skill-authoring
```

| | |
|---|---|
| **Status** | `write-a-skill`: stable. `mods`: experimental. `codex-skill-sync`: written for the author's setup. |
| **Platform** | Any. `mods` works only in Claude Code, in a version with mod support. |
| **Needs** | Nothing for `write-a-skill`. `codex-skill-sync` needs the Codex CLI and PyYAML. `mods` needs `claude plugin validate`. |

The plain command installs `write-a-skill` only. For all three, run `./install-module --with-optional skill-authoring`.

## Use it

| You say | What happens |
|---|---|
| "write a skill for <a task>" | Claude asks about your use cases, drafts the skill, scores it on 17 criteria and asks you to review it. |
| `/mods` or "what mods do we have" | A table of your mods. Then it asks what you want to do. |
| `/mods review <dir or repo url>` | A verdict: LOAD, LOAD WITH CHANGES or DO NOT LOAD. It runs no code of the mod. |
| `/mods create <idea>` | It first checks whether a permission rule, hook or skill does the job. If not, it writes and tests the mod. |
| `/codex-skill-sync` | A report of what would change in Codex. It writes only with `--apply`. Only you can start it. |

`/mods` also has `scout` (find mod ideas in your past sessions), `source` (judge a link or post) and `improve`.
It never installs or loads a mod that you did not approve by name.

## What `codex-skill-sync` shares

It makes copies, not links. It writes one folder for each skill in `~/.agents/skills/`, where Codex reads them.

| It reads | It writes |
|---|---|
| `~/.claude/skills/*/SKILL.md` | `~/.agents/skills/<name>/SKILL.md` |
| `~/.claude/commands/*.md`, except `bmad-*` | `~/.agents/skills/<name>/SKILL.md` |
| Skills of your enabled plugins | `~/.agents/skills/<name>/SKILL.md` |

- The folders `references/`, `assets/`, `scripts/` and `agents/` of a skill travel with it.
- It changes Claude-specific words for Codex, for example `CLAUDE.md` to `AGENTS.md`.
- The copy of `/improve` gets the name `improve-harness`.
- It never writes to `~/.claude` or `~/.codex/skills`. A name that `~/.codex/skills` already has is skipped.
- It keeps a copy that you changed by hand, and names it in the report.
- It skips the plugins of two marketplaces, `ponytail` and `your-vault`.

Edit the Claude file, not the copy. The next run replaces the copy.

The report starts like this:

```text
DRY RUN — nothing written

new skills:        2
   my-skill, another-skill
updated skills:    0
```

## Cautions

- **`codex-skill-sync --apply` writes into `~/.agents/skills` and can delete old copies.** It deletes only copies that carry its own marker. Read the report first. Its list of protected skills is the author's.
- **Some text expects the author's private repo.** It says to write skills or keep mods in `~/your-private-harness` and run `gearbox deploy`. Edit in `~/.claude/skills/` and keep mods in your own repo.
- **One checklist line fails on your setup.** It runs `~/.claude/skills/.s08-verify-dangling-refs.sh`, which expects the whole author setup. Skip that line.
- **`mod_inventory.py` runs `claude plugin validate` on each mod it finds.**

## Install

`./install-module skill-authoring` does the whole install. It skips the lines marked `optional` unless you add `--with-optional`.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/scripts
cp harness/scripts/codex_parity.py harness/scripts/pyres ~/.claude/scripts/
cp -R harness/skills/write-a-skill ~/.claude/skills/
cp -R harness/skills/mods ~/.claude/skills/                 # optional
cp -R harness/skills/codex-skill-sync ~/.claude/skills/     # optional, Codex users only
```

</details>

### Other clients (optional)

`sync_clients.py` also updates Antigravity and a Claude Code profile for GLM models. It expects a Claude home that is under Git.
It also expects Antigravity instructions linked to Claude, and a GLM profile that imports the Claude instructions and links its rules.
Without that setup, use the [routing updater](../INSTALL.md), which leaves optional modules alone.

Preview with `python3 ~/.claude/skills/codex-skill-sync/scripts/sync_clients.py`.
Add `--apply` only after you read the report.

## Check it works

Ask Claude to "write a skill for <a task>". It asks about the use cases before it drafts.

With `mods` installed, this lists your mods and writes nothing:

```bash
python3 ~/.claude/skills/mods/scripts/mod_inventory.py
```

## Remove

```bash
rm -r ~/.claude/skills/write-a-skill ~/.claude/skills/mods ~/.claude/skills/codex-skill-sync
```

## Files

- `harness/skills/write-a-skill/`: the process, a template and the checklist (`references/skill-quality-rubric.md`).
- `harness/skills/mods/`: the modes above and a script that lists your mods.
- `harness/skills/codex-skill-sync/`: `scripts/sync_from_claude.py` and the optional `scripts/sync_clients.py`.
- `harness/scripts/codex_parity.py` and `pyres`: helper scripts.
