# Spec builder (`/spec-builder`)

Writes a project document with you, from your answers to a few questions at a time.
It covers a vision, a brief, a product requirements document (PRD), an architecture, a
business case and more. Nothing goes in as yours unless you said or accepted it, and
each guess is marked.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module spec-builder
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `python3` |
| **Needs** | Optional: Node.js for the question page and drawn diagrams, a web search tool for the `research` mode, the [plan pipeline](plan-pipeline.md) for the next step, [investigation](investigation.md) for the domain contract. |

## Use it

Use it before [`/plan-builder`](plan-pipeline.md) when the work is bigger than one plan.

| You say | What happens |
|---|---|
| `/spec-builder brief`, or "write a brief" | It reads back the purpose, the reader and the stakes. Then it asks 2 or 3 questions at a time and writes `docs/spec/brief.md`. |
| "help me spec this", or "turn this idea into a document" | It reads your files, names the next document to write and waits for your yes. |
| "validate this brief" | It changes nothing. It reports what holds, what fails and what it cannot judge without you. |
| `/spec-builder views` | It turns finished documents into an HTML blueprint, an explainer or a deck. |

The documents go in `docs/spec/` in your project. `docs/spec/log.md` keeps what you said,
and each line of a document cites it. The vision is the exception: it is `VISION.md`, or
the `## Vision` section of `STRATEGY.md`.

The modes are `vision`, `brainstorm`, `research`, `brief`, `prd`, `prd-epic`,
`architecture`, `ux`, `business-case`, `small-docs` and `views`.

You can change the pace at any time:

- `freeform` (default): 2 or 3 questions at a time.
- `coaching`: one question at a time.
- `fast`: at most 7 questions, then a full draft that you correct.
- `headless`: no questions. It runs only when you ask for it.

## Cautions

- **It can also write `domain-contract.json` in your repo.** When an interactive run closes
  a document about your domain, it records the new terms and rules there. This step uses
  scripts from [investigation](investigation.md).
- **The question page starts a small server on your machine.** It runs only when you ask
  for the page.
- **`/spec-builder views` can call other modules.** It uses `/tldr`, `/eli5` and
  `deck-architect`. Install those modules when you want these outputs.

## Install

`./install-module spec-builder` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/references ~/.claude/lib
cp -R harness/skills/spec-builder ~/.claude/skills/
cp harness/references/prototyping.md ~/.claude/references/
cp -R harness/lib/ontology ~/.claude/lib/
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/spec-builder/scripts/check_doc.py --all
```

It prints `OK`. Then type `/spec-builder brief` in a project.

## Remove

```bash
rm -r ~/.claude/skills/spec-builder
rm ~/.claude/references/prototyping.md    # keep it if the plan pipeline is installed
```

## Files

- `harness/skills/spec-builder/SKILL.md`: the skill and its 11 modes.
- `harness/skills/spec-builder/references/`: how a run goes, and the rules for each mode.
- `harness/skills/spec-builder/templates/`: the document templates.
- `harness/skills/spec-builder/scripts/`: the document checks (`check_doc.py`), the progress line and the page renderers.
- `harness/skills/spec-builder/vendor/`: pinned copies of `dagre` (MIT) and `grill-with-ui`, each with its licence.
- `harness/references/prototyping.md`: how to try a doubt as a small prototype before the document closes.
