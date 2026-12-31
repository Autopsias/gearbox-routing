# Office trust layer (`trust-run`, `trust-review` and seven sub-skills)

Checks a memo, deck or workbook before it goes to a board, a client or an investor, and gives you one verdict and one fix list. It sends excerpts of your file to a second model that looks for what is wrong.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module trust-layer
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | Any with `python3` |
| **Needs** | A second model for the cross-vendor reviewer: the Codex CLI, or a packet you paste into another vendor's chat app. Optional: a web search tool for outside facts, `TRUST_CORPUS_DIR` (a folder of Markdown notes the skills may search), `TRUST_MEMORY_DIR` (a folder for run memory), the [council](council.md) module (then the reviewer can be a Codex or Claude guest). |

## Use it

Type the command and name your files.

```text
/trust-run
```

Your agent asks once for the files, the audience and the sources, and whether this is an update of an earlier version. Then it runs the checks. It waits for you at the end, and at the approval of a deck outline if it builds a deck.

You get one verdict for the whole pack:

| Verdict | What it means |
|---|---|
| `ready` | Every must-fix is fixed and checked again. Nothing limits the review. |
| `ready-with-limitations` | No must-fix is open, but a waiver or a gap in the review remains. Each one is named. |
| `blocked` | Something stops a verdict you can use, for example no reviewer from another vendor for a board file. |
| `not-ready` | A must-fix is open. Do not send the file. |

A file can also be marked `not-ready-for-forwarding`: the proof does not travel inside it.

With the verdict you get a fix list, must-fix first, with the file and the place. Claims that the reviewer did not see are listed by name. Differences between the memo and the deck are listed too. Everything is under `.trust/<run_id>/`.

For a board or regulator file, the reviewer must come from another company than the builder, or be a named expert. By default both are Claude models, so have Codex or another chat app ready. Else the verdict is `blocked`, unless a named owner signs off.

## The nine skills

`trust-run` calls the other eight in order. You can also use each one alone.

| Skill | The question it answers |
|---|---|
| `trust-run` | Can this pack go out? |
| `travel-class-router` | How far will the file travel: Internal, Travels, or Board-or-Regulatory? |
| `office-source-packet` | What can the sources support, and where do they disagree? |
| `office-update` | What changed since the last reviewed version? |
| `document-doctor` | Is this `.docx`, `.pdf`, `.md` or `.html` file sound? |
| `deck-architect` | What should each slide claim? |
| `evidence-map` | Which source and workbook cell prove each claim? |
| `workbook-doctor` | Can I trust the formulas and data in this Excel file? |
| `trust-review` | What would a hostile reviewer find? |

A higher travel class means a deeper review. The content can raise the class; only a logged waiver lowers it. The `trust-run` skill starts only when you type it. The others start by name or when your request matches.

## Cautions

- **Excerpts of your file go to the reviewer model.** Sensitive text is redacted and whole sensitive files are not sent by default. Check that your data rules allow the reviewer vendor.
- **Web checks send queries to your search provider.** The skills sanitise confidential claim text first. A restricted board file skips the web check unless a named owner waives that.
- **The review costs several model runs for each round.** It repeats until no must-fix is open or it reaches the round limit. At the limit with a must-fix open, the verdict is `not-ready`.
- **A missing tool lowers the coverage.** Without web search or a notes folder, the run continues and says what it did not check.

## Install

`./install-module trust-layer` does the whole install. Add `--with-optional` to also install the Python packages that read Office files. Set the two folder variables yourself if you want them.

<details>
<summary>Install by hand</summary>

Copy all nine skill folders. The skills find each other by folder name, so keep them side by side.

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/trust-run harness/skills/trust-review ~/.claude/skills/
cp -R harness/skills/travel-class-router harness/skills/office-source-packet \
   harness/skills/office-update harness/skills/document-doctor \
   harness/skills/deck-architect harness/skills/evidence-map \
   harness/skills/workbook-doctor ~/.claude/skills/
```

The document and deck inspectors read Office files with `markitdown`, `python-pptx` and `openpyxl`.

```bash
python3 -m pip install --user "markitdown[docx,pptx,xlsx,pdf]" python-pptx openpyxl  # optional
```

To let the skills search your own notes, point them at a folder of Markdown files. You can also give the builder a folder for run memory:

```bash
export TRUST_CORPUS_DIR=~/notes       # optional: notes the skills may search and read
export TRUST_MEMORY_DIR=~/trust-memory  # optional: standing corrections for the builder
```

A folder named `quarantine` inside `TRUST_CORPUS_DIR` is never searched or read.

</details>

## Check it works

This command shows which tools the skills can use. Replace `TOOL_ONE,TOOL_TWO` with the names of the tools your session has.

```bash
python3 ~/.claude/skills/trust-review/references/scripts/adapter_registry.py --resolve \
    --tools "TOOL_ONE,TOOL_TWO"
```

It prints one line for each operation, such as internal search, web search or reviewer: the provider, `(degraded)` for a weaker fallback, or `unbound` for none. Without `--tools` it assumes no tool servers, so many lines show `(degraded)` or `unbound`.

## Remove

```bash
rm -r ~/.claude/skills/trust-run ~/.claude/skills/trust-review
rm -r ~/.claude/skills/travel-class-router ~/.claude/skills/office-source-packet \
   ~/.claude/skills/office-update ~/.claude/skills/document-doctor \
   ~/.claude/skills/deck-architect ~/.claude/skills/evidence-map \
   ~/.claude/skills/workbook-doctor
```

## Settings and extensions

**Models.** The builder is `opus` and the reviewer is `sonnet` by default. If you cannot reach one, pass `builder_model=` or `reviewer_model=`. The run records the pair.

**Other skills.** These are not in Gearbox. The `pptx`, `docx`, `xlsx` and `pdf` skills from Anthropic are optional. `workbook-doctor` uses the `xlsx` skill's `recalc.py` through `SKILLS_ROOT`. It recommends the finance skills `finance:variance-analysis`, `finance:reconciliation`, `finance:audit-support` and `finance:financial-statements` only when installed. `WD_FINANCE_SKILLS=1` treats all four as present.

**Council reviewer.** It needs the [Council](council.md) module.

**Updates.** `route_checks.py` of `office-update` is not in this repo, so the skill checks every claim again.

**Provider packs.** A provider pack is a Python file that tells the skills how to search your own knowledge tool. Without one they use a folder of Markdown files. Name it `provider_pack_<name>.py` and put it beside `adapter_registry.py`. You can also list its path in `OTL_PROVIDER_PACKS` (paths separated as in `PATH`).

A pack that fails to import, or has a bad provider id, is skipped whole and listed. A pack cannot remove or reorder generic providers. The pack format (`PROVIDERS`, `local_caps()`, `PARSERS`) is described in `pack_loader.py`, and `test_provider_packs.py` has working examples.

## Files

All nine skills are in this one module, under `harness/skills/`, one folder for each name in the table. Shared scripts are in `trust-review/references/scripts/`.
