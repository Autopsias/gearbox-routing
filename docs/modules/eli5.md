# Explainers (`/eli5`)

Turns a subject, a memo or a piece of code into a story-style page with large pictures and few words, for an audience that you name. For a page that you share, its review step can send the figures and source passages to a second model.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module eli5
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Claude Code with the Artifact tool |
| **Needs** | `python3` for the text-width check |

## Use it

| You say | What happens |
|---|---|
| `/eli5 how a git rebase works, for a manager` | Your agent reads the subject, draws it step by step and publishes an Artifact page. |
| `/eli5 this memo for the exec team` | The page retells the argument of the memo and ends on what the reader must do. |
| `/eli5 how does this module work` | Your agent reads your code and explains it with pictures. |

If the audience is not clear, your agent asks one question first. Before it publishes, it writes the page to a local file and checks that the labels fit.

Without the Artifact tool you cannot publish the page. You still have the local HTML file.

## Cautions

- **A page that will travel gets a two-pass review.** The skill prefers a model from another company for it. Check that you may share the source with that model.
- **Check the page before you share it.** Artifacts are private until you share them.
- **The skill is long.** It uses about 24 KB of context when it loads.

## Install

`./install-module eli5` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/eli5 ~/.claude/skills/
```

</details>

## Check it works

Type `/eli5 how a git rebase works, for a non-technical manager`. You get a published page.

## Remove

```bash
rm -r ~/.claude/skills/eli5
```

## Files

- `harness/skills/eli5/SKILL.md`: how your agent reads, plans, draws and publishes the page.
- `harness/skills/eli5/scripts/svg_text_audit.py`: finds picture text that does not fit its box.
- `harness/skills/eli5/references/`: the checks before publishing, and the reasons for the rules.
- `harness/skills/eli5/cowork/`: a version for Claude Desktop that sends you an HTML file. Claude Code does not need it.
