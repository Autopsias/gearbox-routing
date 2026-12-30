# Spec builder (`/spec-builder`)

Writes a project document with you: a vision, a brief, a product requirements document, an
architecture, a design, a business case and more. It asks 2 or 3 questions at a time
and writes each section from your answers. Nothing goes in as yours unless you said
it, and each guess is marked. Use it before [`/plan-builder`](plan-pipeline.md) when the work is
bigger than one plan.

| | |
|---|---|
| **Status** | Optional · stable — has its own tests |
| **Platform** | Any with `python3` |
| **Needs** | Optional: Chrome to check the visual pages, a web search tool for the `research` mode, the [plan pipeline](plan-pipeline.md) for the next step. |

## What you get

- `harness/skills/spec-builder/SKILL.md` — 11 modes, from `vision` to `views`.
- `harness/skills/spec-builder/references/` — how a run goes, and one file for each mode.
- `harness/skills/spec-builder/templates/` — the document templates.
- `harness/skills/spec-builder/scripts/` — the checks (`check_doc.py`), the progress line and the page renderers.
- `harness/skills/spec-builder/vendor/` — pinned copies of `dagre` (MIT) and `grill-with-ui`, each with its licence.
- `harness/references/prototyping.md` — how to try a doubt as a small prototype before the document closes.

## Install

```bash
mkdir -p ~/.claude/skills ~/.claude/references ~/.claude/lib
cp -R harness/skills/spec-builder ~/.claude/skills/
cp harness/references/prototyping.md ~/.claude/references/
cp -R harness/lib/ontology ~/.claude/lib/
```

## Check it works

```bash
python3 ~/.claude/skills/spec-builder/scripts/check_doc.py --all
```

Then type `/spec-builder brief` in a project.

## Remove

```bash
rm -r ~/.claude/skills/spec-builder
rm ~/.claude/references/prototyping.md
```

## Cautions

- The optional question page starts a small server on your own machine. It runs only when
  you ask for the page.
- `/spec-builder views` can call `/tldr`, `/eli5` and `deck-architect`. Install those
  modules when you want these outputs.
