# Executive summaries (`/tldr`)

Turns long sources (reports, contracts, folders, transcripts, code) into a brief that puts the decision first. All outputs come from one list of claims, so they agree with each other.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module tldr
```

| | |
|---|---|
| **Status** | New |
| **Platform** | Claude Code |
| **Needs** | `python3`; Google Chrome for PDF and PNG; `pandoc` for DOCX; the [Explainers](eli5.md) module for the page |

## Use it

| You say | What happens |
|---|---|
| `/tldr <path to a long PDF>` | Your agent asks once about the audience, the outputs, your ask and who sees it. |
| "summarize this for the board" | You get a brief of 3 to 4 pages (PDF and DOCX), an explainer page and a slide deck. Page 1 is the summary. |
| "make a video that explains this" | It also makes a narrated video, after you approve a draft. |

The files are in `tldr-out/<name>/` under your working directory.

You can also pick an infographic PNG, or one HTML file that holds all outputs by depth. The video is made only when you ask for it.

## Cautions

- **Outputs that will travel get a review by a second model.** The skill prefers a model from another company. Check that you may share the sources with it. Answer "just for me" to skip the review.
- **The deck and the video need other tools.** The deck uses your own brand skill if you have one, else plain Marp. The video needs the [video creator](video-creator.md) module.
- **`render.sh` looks for Chrome at the macOS path.** On another system, set `TLDR_CHROME` to your Chrome or Chromium binary.
- **The one-file pack needs more tools.** It uses `uv`, and its test uses Node.js with Playwright.

## Install

`./install-module tldr` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/tldr ~/.claude/skills/
```

</details>

## Check it works

Type `/tldr <path to a long PDF>`. Your agent asks its questions, then writes the outputs under `tldr-out/`.

## Remove

```bash
rm -r ~/.claude/skills/tldr
```

## Files

- `harness/skills/tldr/SKILL.md`: the steps from the sources to the outputs.
- `harness/skills/tldr/scripts/ledger_check.py`: fails an output that has a number not in the claim list, or that changes your ask. It does not check single digits or numbers in words.
- `harness/skills/tldr/scripts/render.sh`: makes PDF, PNG and DOCX files.
- `harness/skills/tldr/assets/` and `references/`: page styles, the brief template and the claim-list format.
