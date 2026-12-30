# Video creator (`/video-creator`)

Makes a narrated MP4 from an article, a PDF, notes or a topic: an explainer of 1 to 4 minutes, or
a lesson of 10 to 20 minutes with chapters. The voice comes first, and each picture
appears on the word that names it. It checks the facts before it renders, and it
reviews its own film before you get it.

| | |
|---|---|
| **Status** | Optional · experimental |
| **Platform** | macOS (tested). Linux: the base route only, not tested by us. |
| **Needs** | `ffmpeg`, Chromium through Playwright, and about 1.2 GB of voice and speech models, which the setup script downloads. For the studio look: [Blender](https://www.blender.org/). [Machine governor](govrun.md), so that two renders wait for each other. |

## What you get

- `harness/skills/video-creator/SKILL.md` — the routes: film, street style, theme packs.
- `harness/skills/video-creator/scripts/lv.py` — the one command. `lv.py make` takes a film from the text to the finished MP4.
- `harness/skills/video-creator/studio/` — the Blender scenes.
- `harness/agents/{set-designer,video-maker}.md` — the two subagents that build a film.

## Install

```bash
mkdir -p ~/.claude/skills ~/.claude/agents
cp -R harness/skills/video-creator ~/.claude/skills/
cp harness/agents/set-designer.md harness/agents/video-maker.md ~/.claude/agents/
```

Then run the setup once, in a Python environment of its own. Read the script first: it
installs packages and downloads the models.

```bash
python3 -m venv ~/.cache/video-creator/venv
source ~/.cache/video-creator/venv/bin/activate
bash ~/.claude/skills/video-creator/scripts/setup.sh
```

## Check it works

```bash
python3 ~/.claude/skills/video-creator/scripts/lv.py --help
```

Then type `/video-creator` with a short text.

## Remove

```bash
rm -r ~/.claude/skills/video-creator
rm ~/.claude/agents/set-designer.md ~/.claude/agents/video-maker.md
```

The models are in `~/.cache/video-creator/`; delete that folder to get the space back.

## Cautions

- **Licences of what the setup downloads.** This repo ships none of it. PyMuPDF is AGPL or
  commercial. Each Piper voice has its own licence. The Inter and JetBrains Mono fonts
  are under the Open Font License. Check them before you sell a video.
- `edge-tts` sends the text of your film to a Microsoft service. The skill's own voices
  (Kokoro, Piper) work on your machine.
- A studio film can use the processor for a long time. Render when you do not need the machine.
