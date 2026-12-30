---
name: codex-skill-sync
description: |-
  Mirrors canonical Claude skills, commands and enabled-plugin skills into
  ~/.agents/skills so Codex loads the same set. Use when a skill was added, edited or
  removed on the Claude side and Codex should see it, for Gearbox updates across
  Claude, Codex, Antigravity and Claude/GLM, or when the user says "sync my
  Codex skills", "does Codex have that skill", "update the Codex mirror", "why is
  Codex running an old version of this skill", or asks whether Codex and Claude are
  in step. Not for authoring a new skill (write-a-skill) and not for the
  hand-authored Codex ports under ~/.codex/skills, which this never touches.
disable-model-invocation: true
---

# Codex skill sync

Claude is canonical. Codex reads its own roots, so the two drift the moment a skill
changes — this makes the mirror a generated artifact instead of a copy someone has to
remember to update.

`gearbox deploy` runs the apply form automatically after it successfully renders the
Gearbox-owned Codex ports. Use the commands directly for diagnosis or an immediate
manual refresh:

```bash
~/.claude/scripts/pyres yaml | xargs -I{} env {} ~/.claude/skills/codex-skill-sync/scripts/sync_from_claude.py          # report only
~/.claude/scripts/pyres yaml | xargs -I{} env {} ~/.claude/skills/codex-skill-sync/scripts/sync_from_claude.py --apply  # write
```

Always read the dry run before applying. The script is idempotent: a second run with
nothing changed reports zero writes, so any non-zero number is real drift.

## Check all four clients

- [ ] Run `~/.claude/scripts/gearbox clients`. Read missing, stale and disabled names.
- [ ] Read `Gaps between the clients`: the hooks that Codex and Antigravity do not run, and the
  skills that work in one client only. A gap may merge when the skill says so in one line, as
  `skills/mods/SKILL.md` does under its title. `NOT DECLARED` means that the line is missing.
- [ ] For a source change, use `~/.claude/scripts/gearbox deploy` after the merge.
- [ ] For pending Antigravity or GLM copies only, use `~/.claude/scripts/gearbox clients --apply`.
  Keep local conflicts intact. Check the printed backup folder before any recovery.
- [ ] Repeat the check. Open `/skills` in Antigravity and check the specific workflow.
  Refresh that menu with `/skills reload`. Verify GLM in the separate Claude profile.

Antigravity can discover a project shortcut before a personal skill. Check the selected
source. A Codex-only name in a shared shortcut can leave an apparently available skill unusable.

## What it mirrors

| Source | Into |
|---|---|
| `~/.claude/skills/*/SKILL.md` | `~/.agents/skills/<name>/` |
| `~/.claude/commands/*.md` (except `bmad-*` project commands) | same |
| skills of every **enabled** plugin in `installed_plugins.json` | same |

Supporting `references/`, `assets/` and `scripts/` directories travel with the skill,
so a mirrored skill can open the files it cites.

## Five rules it will not break

1. **A Gearbox Codex port wins.** Any name `~/.codex/skills` already owns is skipped.
   Those are hand-authored ports, and that tree is a deploy target this script must
   never write to.
2. **A skill Claude symlinks back to is skipped.** Eleven live in `~/.agents` (or
   `~/.local/share/ego/ego-skills`) and are linked into `~/.claude`; for those the arrow runs
   the other way, and writing one edits the Claude side through the link.
3. **Nothing is overwritten if content would be lost.** A mirror is replaced only when
   the incoming text accounts for every line it already has. Otherwise the script
   reports it and moves on.
4. **Claude-isms are translated.** `CLAUDE.md` → `AGENTS.md`, `Skill(skill='bmad-bmm-x')`
   → `$x`, Claude attribution dropped. Copying them verbatim would describe the wrong
   harness.
5. **Only generated mirrors are removed.** When a source disappears, becomes Claude-only,
   or gains a Gearbox Codex port, the old mirror is deleted only when its `SKILL.md`
   carries this sync's provenance marker. Manual, protected, and reverse-symlinked skills
   are never removed.

## Reading the report

- **new / updated** — written (or would be, on a dry run).
- **removed** — a generated mirror no longer has a mirrorable Claude source.
- **skipped** — a dedicated port or a link back to its source. Agent definitions and
  project-specific BMAD commands are outside the sync.
- **protected** — an existing edition or unmatched local instructions. Each entry names
  both files and counts distinct source instructions absent from the mirror and supporting
  files that differ or are missing. Review differences against `references/held-back-skills.md`.

Preserve client-specific behavior in a tracked port before retiring a local edition.
Do not edit a generated mirror by hand.

## Gotchas

Every one of these was observed, not imagined.

- **2026-12-12 — a local ship-tail copy still stopped after green checks.** The
  dedicated port now reads the deployed workflow and its current references.
  The renderer moves the old folder intact to `~/.agents/skills-disabled/`.
- **Writing through a symlink edited the Claude canon.** Eleven skills (`tdd`, `diagnose`,
  `write-a-skill`, `grill-me`, `grill-with-docs`, `improve-codebase-architecture`,
  `setup-matt-pocock-skills`, `orca-cli`, `orca-computer-use`, `orchestration`, plus
  `ego-browser`) are installed externally and symlinked *into* `~/.claude/skills`. Mirroring them wrapped the
  Claude-side file. Rule 2 exists because of this. Symptom: the sync never settles,
  reporting the same handful of skills as changed on every run.
- **Hand-rolled YAML frontmatter broke 65 skills in one pass.**
  Descriptions carry colons, quotes and `>`. The script emits frontmatter through
  PyYAML for that reason. An unparseable skill is an absent skill, so validate after
  any change to `render()`:
  `~/.claude/scripts/pyres yaml | xargs -I{} env {} -c "import yaml,pathlib; [yaml.safe_load(p.read_text().split('---')[1]) for p in pathlib.Path.home().glob('.agents/skills/*/SKILL.md')]"`
- **Codex truncates descriptions to roughly the first eight words.** It
  warns when it does. Put the verb and the object in the opening sentence, and prune
  skills you do not use: fewer skills means longer visible descriptions.
- **A blanket "Claude"→"Codex" replace corrupted 78 filesystem paths.**
  It produced `~/.Codex/`, which exists nowhere, and identifiers like `Codex-ai`. Never
  bulk-replace the vendor name; the translation table above is deliberately narrow.
- **A stale mirror instructed `git commit --no-verify`** where the current
  source forbids it. Staleness is not cosmetic; it inverts safety rules.
- **Removed Claude skills stayed installed in Codex.** The sync updated and
  added mirrors but never retired one, despite documenting removal. Cleanup now requires
  the generated provenance marker; name matching alone is never permission to delete.
- **A destination symlink redirected a mirror write outside the skill root.**
  The sync now refuses a skill or supporting-file destination containing a nested symlink,
  validates every destination before its first write, and honours deploy root overrides.

## Verifying it worked

Read the mirror as Codex sees it, never as a file on disk:

```bash
codex exec --sandbox read-only -m gpt-5.6-luna \
  "List every skill available to you and quote the description you see for <name>."
```
