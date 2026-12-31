# Video creator (`/video-creator`)

Makes a narrated MP4 video from an article, a PDF, notes or a topic. Setup downloads about 1.2 GB of models, each video costs model usage, and the `edge-tts` voice sends your text to Microsoft.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module video-creator
```

| | |
|---|---|
| **Status** | Experimental |
| **Platform** | macOS (tested). Linux: the base route only, not tested by us. |
| **Needs** | `ffmpeg`, Chromium through Playwright, and about 1.2 GB of models, which the setup script downloads. [Blender](https://www.blender.org/) for the default studio look. |

## Use it

| You say | What happens |
|---|---|
| `/video-creator` with a short text | Your agent asks who watches, the one takeaway, the length (default 90 seconds), the theme and how much story. |
| "make an explainer video of this PDF" | Two subagents write the story and build the scenes. You get a draft page to check. |
| "make a lesson video of this chapter" | A lesson of 10 to 20 minutes with chapters. |
| "approved" (after the draft) | You get `video.mp4` with subtitles you can switch off, and `player/video.html`. |

The program checks that numbers have a source line before it renders. You approve the story, facts and look on the draft. Voices in Portuguese (Portugal) and Spanish (Spain) are optional.

## Cautions

- **`edge-tts` sends the text of your film to a Microsoft service.** It is the default voice for Portuguese (Portugal). The Kokoro and Piper voices run on your machine.
- **Long videos cost money.** One measured 12-minute lesson cost $7.96 up to the first draft. Corrections come on top.
- **Check the licences before you sell a video.** This repo ships none of the downloads. PyMuPDF is AGPL or commercial. Each Piper voice has its own licence. The Inter and JetBrains Mono fonts are under the Open Font License.
- **A studio film can use the processor for a long time.** Render when you do not need the machine. With the [machine governor](govrun.md), heavy steps wait for free cores.

## Install

`./install-module video-creator` copies the files. Then run the setup yourself. Read the script first: it installs packages and downloads the models.

<details>
<summary>Copy the files by hand</summary>

```bash
mkdir -p ~/.claude/skills ~/.claude/agents
cp -R harness/skills/video-creator ~/.claude/skills/
cp harness/agents/set-designer.md harness/agents/video-maker.md ~/.claude/agents/
```

</details>

Run the setup once, in a Python environment of its own.

```bash
python3 -m venv ~/.cache/video-creator/venv
source ~/.cache/video-creator/venv/bin/activate
bash ~/.claude/skills/video-creator/scripts/setup.sh
```

For the studio look, also install Blender (`brew install --cask blender`). Without Blender, set `"look": "flat"` in `film.json`. The flat look shows cards and charts.

## Check it works

```bash
python3 ~/.claude/skills/video-creator/scripts/lv.py --help
```

It prints the command list. Then type `/video-creator` with a short text.

## Remove

```bash
rm -r ~/.claude/skills/video-creator
rm ~/.claude/agents/set-designer.md ~/.claude/agents/video-maker.md
```

The models are in `~/.cache/video-creator/`. Delete that folder to get the space back.

## Files

- `harness/skills/video-creator/SKILL.md`: the routes (film, street style, theme packs).
- `harness/skills/video-creator/scripts/lv.py`: the one command. `lv.py make` takes a film from the text to the MP4.
- `harness/skills/video-creator/studio/`: the Blender scenes.
- `harness/agents/{set-designer,video-maker}.md`: the two subagents that build a film.
