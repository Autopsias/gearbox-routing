# Scenes by hand: lessons, the street style, a figure-led video

Read this file only when SKILL.md sends you here. The film route (FILM.md) makes every other video for a small part of the cost.

`LV` means `python3 ~/.claude/skills/video-creator/scripts/lv.py`.

## Contents

- [Files in this skill](#files-in-this-skill)
- [Build freeze](#build-freeze)
- [Reviewers](#reviewers)
- [Styles](#styles)
- [Theme packs (brand packs)](#theme-packs-brand-packs)
- [Make a theme for a repo](#make-a-theme-for-a-repo)
- [0. Setup (once per machine)](#0-setup-once-per-machine)
- [1. Analyse the context -> brief.md](#1-analyse-the-context---briefmd)
- [Lesson mode (curriculum lessons: whole source, 10 to 20 minutes, chapters)](#lesson-mode-curriculum-lessons-whole-source-10-to-20-minutes-chapters)
- [Story first (mandatory)](#story-first-mandatory)
- [2. Script -> script.json (then lv.py narrate writes storyboard.md)](#2-script---scriptjson-then-lvpy-narrate-writes-storyboardmd)
- [3. Voice-over -> lv.py narrate DIR](#3-voice-over---lvpy-narrate-dir)
- [3b. Other languages: ONE video, extra audio + subtitle tracks](#3b-other-languages-one-video-extra-audio--subtitle-tracks)
- [4. Compose -> scenes.html](#4-compose---sceneshtml)
- [5. Check before rendering -> lv.py lint DIR, lv.py stills DIR](#5-check-before-rendering---lvpy-lint-dir-lvpy-stills-dir)
- [5b. Fact-check (mandatory) -> claims.json, lv.py factcheck DIR](#5b-fact-check-mandatory---claimsjson-lvpy-factcheck-dir)
- [6. Render -> lv.py render DIR](#6-render---lvpy-render-dir)
- [7. Review the output -> lv.py qa DIR, then look](#7-review-the-output---lvpy-qa-dir-then-look)
- [8. Deliver](#8-deliver)
- [Notes](#notes)

## Files in this skill

- `scripts/lv.py`: the one command line for every step below. Run it, don't read it: `python3 ~/.claude/skills/video-creator/scripts/lv.py <command> DIR`
  
  Commands: `theme|init|ingest|lang|narrate|dub|lint|stills|render|tracks|player|package|qa`; `lv.py` with no command prints usage.
  The work sits in `scripts/lv_*.py` modules beside it (one per step group); `scripts/test_lv_unit.py` and `scripts/test_lv_engine.py` are its tests (`fixtures/lesson/` is the 3-scene sample lesson).
- `scripts/setup.sh`: one-time setup, below.
- `REVIEW-RULES.md`: the owner's standing rules, pasted into every reviewer brief.
- `STREET.md`: the street stage kit, in-world number placements and the continuity check, for videos set in one place.
- `MODERN.md`: the modern kit (type, icons, animated charts on white plates) and the hybrid kit (modern plus clean flat illustrations).
- `design/`: the Dojo design system (`components.css`, `themes/neutral.css`, `runtime.js`, `DESIGN.md`, `player.html`).
  `lv.py init DIR [--theme NAME|PATH.css]` copies it into each project as `_ds/theme.css` (components, then the theme, then the pack's extra CSS); read `DIR/_ds/DESIGN.md` before composing.

## Build freeze

While a deliverable video is being built, do not change engine, lint or skill files. Finish and deliver the video first, then change the skill on a branch. The cache is keyed per scene, so a change to lint, tests or docs does not invalidate it, but an engine change still does.

## Reviewers

Every reviewer brief (Codex and Claude, design, wording, /ui-craft) carries `REVIEW-RULES.md` word for word. Drop any finding that breaks one of its rules.

## Styles

Offer the owner three styles before composing; modern is the default for business videos:
- **modern**: type, icons and animated charts (MODERN.md).
- **hybrid**: modern plus one clean flat illustration per scene beside the data (MODERN.md, section 3).
- **street**: one illustrated place that every scene plays on (STREET.md).

`LV init DIR --style modern|hybrid|street` records it in `script.json` and sets the body class.

## Theme packs (brand packs)

The engine is brand-neutral. A brand lives only in its pack: neutral is the default, and each brand is one pack. Never put brand colours, logos, fonts or marks in the engine.


A theme pack is `<name>.css` (tokens; the first comment may say `(lv-brand: Name)`), an optional `<name>.json` and asset files `<name>-*` beside it.
The engine alone is neutral. Settings in `<name>.json` (all optional): `brand` (brand-mark text), `kicker_prefix` and `kicker_fields` (the title-card kicker is the prefix, then these `lesson` fields of script.json, joined with " · "),
`storage_key` (prefix of the player's saved-progress key), `lessons_global` (name of the lessons global that `lesson.js` registers), `media_root` and `media_env` (where `package` writes; the second argument and `LV_MEDIA` come first),
`extra_css` (a CSS file beside the pack for brand-only components; it is an asset of the pack, never listed as a theme),
`studio` (colours of the room and the objects of the studio look: `lv_studio.py`, `PALETTE`).

**Finding a theme by name** (first match wins; the engine prints the file it used):
1. a path given to `--theme`;
2. the folders in `LV_THEMES` (a path list);
3. `<git top level of the current directory>/.claude/video-themes/`;
4. `assets/video-theme/` of every sibling skill (so the pack of a brand skill works from every repo; the same name twice at this level stops the run and prints both paths);
5. the engine's `design/themes/` (neutral only).

**No name:** `script.json` names it, else `LV_DEFAULT_THEME`, else the one pack in the repo's `.claude/video-themes/` (two or more stop and list them), else neutral. Neutral is the default only for a new project:
a lesson whose `script.json` exists and has no `theme` stops until `LV_DEFAULT_THEME` is set or `--theme` is passed. A named theme that is not found stops the run and lists the names found at each level; the engine never uses another theme in its place.
`script.json` records the name when it was found by name, an absolute path only when a path was given.

## Make a theme for a repo

For a repo with no video style yet (`LV themes` lists none for it). Run it from inside that repo.
1. **Read the brand** from what the repo already has: its own CSS or design tokens, its logo, its README, and a brand skill if one exists. Take colours, the font and the corner radius from there; do not guess them.
2. **Ask the owner only** for the accent colour, the brand mark (a logo file or a name), and a font when its licence allows it. Never download a brand font without the owner's yes: fonts have licences. A pack may carry font files as `<name>-*` assets.
3. `LV theme new NAME [--repo PATH]` writes `<repo>/.claude/video-themes/NAME.css` and `NAME.json` from the neutral pack, every token with a one-line note. It never overwrites a pack. Edit the token values; keep the names.
4. `LV theme check /abs/path/NAME.css`: every required token is present (read from `components.css`), every text and background pair meets WCAG AA (3:1 for text of 24px or more, 4.5:1 otherwise), the settings keys are known, and every asset the pack names sits beside it as `NAME-*`. One line per fault, exit 1 on any. Fix and re-run until it passes.
5. `LV theme sheet /abs/path/NAME.css [--out PNG]`: one still per layout on one contact sheet. Use the absolute path of the css file: a bare name could find a pack of the same name in `LV_THEMES` first. Show the sheet to the owner and change what they dislike.
6. Commit the pack (css, json and assets) in that repo.

Below, `LV` means `python3 ~/.claude/skills/video-creator/scripts/lv.py`.

Progress checklist (copy it, tick each line when the step is done):

- [ ] 1 brief.md written
- [ ] 2 script.json written and re-read against the brief
- [ ] 3 `LV narrate DIR` run, pace checked
- [ ] 3b each extra language: `LV lang`, translated, `LV dub`
- [ ] 4 scenes.html composed
- [ ] 5 `LV lint DIR` at 0 FAIL, every contact sheet looked at
- [ ] 5b `claims.json` written, `LV factcheck DIR` passes (claims.md)
- [ ] 6 `LV render DIR` done
- [ ] 7 `LV qa DIR` passes, visual checklist passed
- [ ] 8 delivered: `LV player DIR`, then `LV package DIR` for a lesson

## 0. Setup (once per machine)

If `~/.cache/video-creator/models/kokoro-v1.0.onnx` is missing, run `bash ~/.claude/skills/video-creator/scripts/setup.sh`.
It installs ffmpeg and the Python packages and downloads voice and Whisper models and fonts from GitHub
releases (works where Hugging Face is blocked), reusing an old `~/.cache/lesson-video` download if present.
Free, CPU only; Apple Silicon is fine.
On a Mac with Homebrew Python (which refuses global `pip install`), make a venv first and run everything with it:
`python3.12 -m venv ~/.cache/video-creator/venv && export PATH=~/.cache/video-creator/venv/bin:$PATH`, then `setup.sh`, then `LV` as above.

## 1. Analyse the context -> `brief.md`

If the source is a URL, PDF or HTML file, run `LV ingest DIR SOURCE` first: it writes `source/article.md`
(with `[IMAGE n]` markers and figure captions) and the images to `assets/` + `source/images.json`. If a site
blocks the download, save the page or PDF and ingest the file. A saved HTML page works with its images folder
beside it: relative image paths are read from the page's own folder (`Page.html` + `Page_files/`).
**Look at every image** (Read it) and note in the brief which ones carry meaning (diagrams, charts, key
photos) and which are decoration. Sharp enough means at least ~1.25x the size it will be shown.

Read the source and its context (surrounding lessons or pages, CLAUDE.md, content rules). Write `brief.md` with:
- Audience, and where they watch (phone, sound off at first?).
- **The one takeaway** in one sentence, and what the viewer can do afterwards.
- Key facts copied verbatim with their source; numbers exactly as the source gives them.
- Constraints: content rules, names not to say, claims not to make. Don't promise things the source doesn't.
- Pronunciation watch-list (names, acronyms, numbers) and target length (default 90 to 120 s).
- Images to use, one line each: file, what it shows, which scene, what to highlight, the credit line.

**Long sources** (over ~1,500 words): don't cram. Pick what serves the takeaway and note the cut in the
brief. (In lesson mode nothing is cut: see "Lesson mode".) Up to ~4 min: one video in 3 to 6 chapters (`"chapter"` on each first scene; kicker "Chapter N ·
Title"). Longer: a series of 2 to 4 min videos, each with its own takeaway; propose it, make part 1 first.

## Lesson mode (curriculum lessons: whole source, 10 to 20 minutes, chapters)

Use it when asked for a lesson, or when `script.json` carries a `lesson` block. It replaces "pick what serves the takeaway" and the 1 to 4 minute target.

- **Length and chapters.** 10 to 20 minutes when the source has that much; a shorter source makes a shorter lesson and is never padded; under 5 minutes it is one chapter.
  Chapters run 3 to 5 minutes with 7 to 12 scenes each. Put `"chapter": "Title"` on the first scene of every chapter, including the very first scene
  (the MP4, the player and the package all read the chapters from there).
- **`coverage: full`** in the brief. Every section of the source, in the source's order, with the why, an example and what it means for the viewer.
  Cut nothing; if it does not fit, the course gets another lesson. Numbers verbatim. Reason through each point in your own words; do not read the source aloud.
  `brief.md` carries a **coverage map**: one row per source section, with the lesson, chapter and scene that covers it. After the last `qa` run, add the same
  map to `qa.md` (`qa` rewrites that file, so do it last) with a **Coverage** result: every row names its scene; a row without a scene is a fail, and the fix is a new scene or
  a new lesson, never a cut. A fresh sub-agent that has not seen the script then reads the source and `transcript-en.txt` (the English transcript `qa` saves)
  and lists any section the lesson skips or gets wrong; fix each item or explain it in `qa.md`.
- **Closing.** The last scene of every lesson is a **recall prompt** (two or three questions the viewer answers aloud or on paper, from this lesson only), followed by
  a **one-line bridge** to the next lesson ("Next: ..."). The last lesson of a course has no bridge.
- **Title card** (first scene): kicker from the theme (`kicker_prefix` and `kicker_fields`), the lesson title, `Lesson N of M`,
  and `Source checked <date>`. These come from `script.json`, so they also reach the package:
  `"source": "<url or citation>"`, `"source_checked": "YYYY-MM-DD"`, and `"lesson": {"slug": "<NNN-slug>", "n": 1, "of": 3, "level": "Beginner", "week": "Week 4"}` (the fields that the theme names in `kicker_fields`).
- **Credits.** Every figure shows its credit; an article lesson has a credit scene for the article and its author.

## Story first (mandatory)

Before `lv.py init` builds any scene, follow [STORY.md](STORY.md): a beat sheet on one recurring thread,
the owner's approval of the storyline, a story check before render and a watch-through after it.
A video that walks the source section by section is a summary, not a story, and is not delivered.

## 2. Script -> `script.json` (then `lv.py narrate` writes `storyboard.md`)

Fields: `title, brand, format, voice, speed, lead_in, gap, tail, pronounce{}, caption_replace{}, thumbnail_at`,
and `scenes[]` of `{id, purpose, layout, visual, narration, tail?, min_dur?}`.
`pronounce` adds to the shared English name respellings in `design/pronounce-en.json` (the project's entry wins): add a brand name there once a Whisper check proves its respelling.
`format` is `landscape` (default, 1920x1080, 16:9 for a computer) or `portrait` (1080x1920; only when the user asks for a phone video; see DESIGN.md). Set it before `lint` and `stills`: every command reads it.

Rules for a good script:
- 7 to 12 scenes, each with ONE job (purpose) and 4 to 20 seconds of voice. Hook in the first 5 s, payoff last.
- Arc: hook -> the belief or problem -> evidence -> the principle -> why it matters here -> how to use it
  (concrete, copyable) -> recap -> one closing line.
- Write for the ear: short sentences, second person, numbers spelled out ("forty percent", with
  `caption_replace` {"forty percent": "40%"}). Hard-to-say names go on screen, not in the voice.
- Put `[[cue]]` markers right before the word a visual should land on. `[pause 0.6]` adds silence.
- On-screen text is the skeleton, the voice is the flesh: max ~12 words of new text per scene, never a
  paragraph, never the narration verbatim except for a key phrase.
- `visual` describes exactly what the viewer sees and which cue triggers each element.
- Images from the source go in `ds-figure` scenes: the narration names what the highlight box shows, one
  part per cue. Prefer the source's diagram over redrawing it; redraw a chart natively (`ds-bars`) only
  when the image is blurry or cluttered. Every figure shows its credit; use only images the user may reuse.
- `lang` and `voice`: `en` -> `kokoro:af_heart` (or `kokoro:bf_emma` / `kokoro:bm_george` British,
  `kokoro:am_michael`); `es` -> `piper:es_ES-davefx-medium` (Spain; `kokoro:ef_dora` is Latin American);
  `pt-PT` -> `edge:pt-PT-RaquelNeural` (Microsoft neural voice via edge-tts, an unofficial client of a Microsoft service: read its terms before you publish; clearer than
  `edge:pt-PT-DuarteNeural`). Edge voices need internet and
  speech.platform.bing.com allowed (cloud: the environment's Allowed domains). **There is no fallback voice:**
  if edge-tts fails, the Portuguese track stops, the error and the edge-tts version are printed, and the lesson is left
  "pt-PT pending" (below). Never substitute the Brazilian voice. Speed 0.9 to 1.0. Piper voices download on first use.

Re-read the script against the brief: facts checked, takeaway obvious, every scene has a visual idea.

## 3. Voice-over -> `lv.py narrate DIR`

Voices each sentence, inserts pauses, writes `narration.wav`, `audio/<scene>.wav`, `timing.json/js` (scene
and cue times), `captions.srt` and `storyboard.md`.
Check the printed pace: 130 to 145 words per minute over the whole video (pauses included); lint fails outside it. Adjust text or `speed`, re-run.

**Scene cache.** `narrate` voices again only the scenes whose text, pronunciation, voice, voice model file, speed or timing settings changed, and keeps the audio file of every other scene
(it prints "N scene(s) voiced, M kept"). The record lives in `DIR/.lvcache/`; a scene is found by its id, so adding, removing or moving a scene leaves the others kept.
`qa` likewise keeps the transcription of a scene whose audio file, expected text, language, Whisper model and scoring settings are the same, and writes both counts in `qa.md`
(row `voice/reuse`). When `narrate` kept scenes, `qa` also voices one of them again (random, seed printed) and compares it with the kept file (row `voice/stale-check`); a difference fails `qa`.
Pass `--full` to any command (`lv.py narrate DIR --full`, `lv.py qa DIR --full`) to ignore the record and make everything again: use it after you change the voice model by hand, or when a result looks stale.
A deploy of the engine during a run stops that run with one line ("run this step again"); a changed engine or tool version makes every scene new once.

## 3b. Other languages: ONE video, extra audio + subtitle tracks

The picture stays English; other languages are extra audio and subtitle tracks in the same `video.mp4`.
Finish English first.
For each language, `lv.py lang DIR es` (or `pt-PT`, ...) creates `DIR/<lang>/script.json` with the voice set;
translate the narration of every scene yourself (same scene ids; cues are ignored here):
- Natural spoken language for that country, not word for word (pt-PT is not pt-BR: "ecrã", "equipa", "tu";
  es-ES: "ordenador", "vale"). Spell numbers out and add matching `caption_replace` entries.
- pt-PT keeps technical terms in English (cloud, data layer, software): say them as a Portuguese
  speaker at work says them, and add a `pronounce` entry when the voice reads one badly.
- **Fit the English scene lengths.** PT and ES run 15 to 25 percent longer, so translate tight: about the
  same word count as the English, shorter words, drop fillers.
Then `lv.py dub DIR <lang>`: it voices each scene at the English scene start, speeds up (max 1.12x) or
tightens pauses only when needed, and writes `narration.wav` and timed captions. Any scene cut short or
sped up needs a shorter translation; run `dub` again. A finished dub adds its language to `"dubs"` in the English
script.json by itself; `render` (or `lv.py tracks DIR` on an existing render) muxes every language in, English audio
default and subtitles off by default.
**pt-PT pending:** when `dub` cannot reach edge-tts it moves `pt-PT` from `"dubs"` to `"pending"` in script.json (reason in `pt-PT/pending.txt`)
and the lesson goes on with English and Spanish only: `qa` shows a WARN (not a FAIL), `package` writes only the voices that exist plus the pending flag, and the
player hides the missing voice. When edge-tts works again, run `dub DIR pt-PT`, then `tracks DIR`, then `package DIR` again: the voice file is added. `qa` checks the tracks and transcribes every dub back. A dub WER
warning on a 2 to 3 word line (pt-PT "Tenta" heard as "Tente") is Whisper, not the voice: leave it. The WER does not count numbers written as digits ("45", "3.5") nor a difference made
only of words in `pronounce` or English words the dub keeps from the same English scene (titles the dub's recogniser
cannot spell), nor a difference that sounds alike (Whisper's Brazilian "controle" for pt-PT "controlo").

## 4. Compose -> `scenes.html`

`lv.py init DIR` copies the design system into `DIR/_ds` (read `_ds/DESIGN.md` first). One
`<section class="ds-scene" data-scene="ID">` per scene, built only from Dojo components. Every element
gets `data-anim` and `data-in="@cue"` (or `+secs` / `end-1`). Keep the `timing.js` and `_ds/runtime.js`
script tags at the end of body. Rules:
- One focal point per scene; accent colour on one idea; one `is-dark` scene for the big idea.
- Things appear when said; all visible 0.8 s before the scene ends.
- Lists appear item by item on cues; numbers count up; contrasts use strike / vs.
- Prompts to try go in `ds-prompt` (anim `type`).
- A video that follows one person or vehicle through one place: build it on [STREET.md](STREET.md) (one backdrop behind every scene, numbers on the objects in the world, the continuity check).
- A business video: build it on [MODERN.md](MODERN.md) (modern or hybrid).
- At most 3 numbers said per scene and at most 3 data values shown on screen per scene (lint FAILs either). On screen a range
  (55-64%) is one value; mark text that is not data with `data-num="axis"` (ticks, scale ends, timeline years) or
  `data-num="label"` (a context year such as "share in 2032"); a chart that reveals its points one by one carries `data-steps`,
  and each reveal step (`data-in`) may add at most 2 values. A year that is the point of the scene stays unmarked and counts. Say each number once in the whole video. A scene that says numbers holds 3 s plus 1 s per number once fully built.

## 5. Check before rendering -> `lv.py lint DIR`, `lv.py stills DIR`

`lint` fails on overflow, content in the caption zone or outside the safe area, colliding text, captions
over content or over 2 lines, unknown cues, late reveals, text under 24 px, pace outside 130 to 145 wpm, more than 3 numbers said or shown in a scene, a number said twice, an infographic held less than 3 s plus 1 s per number, a chart mark drawn more than 2% of the axis away from its value (`off-scale`). Fix until **0 FAIL**. Then `stills` writes a frame per cue and per scene end,
plus `contact-N.png` sheets. **Look at every sheet** (Read the PNGs) against the Visual checklist below
and fix what you see, before the full render.

## 5b. Fact-check (mandatory) -> `claims.json`, `lv.py factcheck DIR`

Before render, list every claim the video says or shows in `claims.json`: `{"claims": [{"id", "scene", "said", "on_screen", "source", "passage", "verdict", "note"}]}`.
`source` names the document, `passage` quotes the words that support the claim, `verdict` is `supported` or `derived` (`derived` needs the arithmetic in `note`).
Any other verdict, a claim with no source or passage, or a number said or shown that no claim of its scene holds is a FAIL.
`factcheck` writes the claim table `claims.md`; `render` runs it first and stops on any FAIL. Fix the script or find the source; never mark a claim supported without the passage.

## 6. Render -> `lv.py render DIR`

Captures every frame (30 fps) in parallel headless Chromium, encodes H.264, normalises the voice to
-16 LUFS, adds an AI-generated metadata comment, writes the chapters into the MP4 (so VLC, QuickTime and YouTube show them),
writes `video.mp4` and `thumbnail.png` (1 to 2 min for 100 s on 4 cores).
Measured on a 12-core Mac: a 10.7 minute lesson renders in about 7 minutes (three voices), `qa` takes about 5 more.
For a lesson, start `render` (and `dub`, `qa`, `package`) with `run_in_background` and check on it with short calls: a long silent command is stopped. Optional `music` + `music_volume` ducks a
licensed or CC0 bed under the voice.

**Only the scenes a change touches are captured again.** Each scene is its own H.264 piece in `DIR/.lvcache/render-soft/`, with the progress bar and chapter marks hidden; the pieces are joined by stream copy and the bar and marks are drawn over the joined picture (one more encode of the whole video). A piece is kept when everything that decides its frames is unchanged: its HTML, its timing relative to its start, its frame samples, the files of `_ds`, the page outside the scenes, its images and the engine and tool versions. Narrate pads every scene to a whole number of frames (under one frame each), so a longer or shorter scene moves the scenes after it by whole frames and only the edited scene is captured again; a lesson narrated by an older engine keeps its timing until narrate runs again. The run prints `render-soft: N scene(s) captured, M kept`. Pass `--full` to capture every scene again. `qa` captures up to 3 kept scenes again (seed printed) and compares them with the frames recorded at capture (row `video/stale-check`); a difference fails `qa`, names the scene and says to run `render --full`. A scene shorter than one frame stops render with its id.

Captions are **never burned in**. `video.mp4` carries one switchable subtitle track and one audio track per language; each language also has its own `captions.vtt`. The old `"captions"` field is ignored.

## 7. Review the output -> `lv.py qa DIR`, then look

`qa` re-runs lint and checks durations, size, subtitle tracks, **chapters** (`ffprobe -show_chapters` must list every chapter in `video.mp4`), the fact-check, loudness, dead air, frozen picture, images,
and **transcribes each scene back with Whisper** in the video's language to
compare with the script (word error rate; PT and ES allow more; read the listed differences). It writes
`qa.md`, `transcript-en.txt` (the English transcript, for the coverage check) and fresh stills and contact sheets. Then do the visual review yourself:

**Visual checklist** (every contact sheet, plus 3 or 4 frames from `video.mp4` at cue times):
1. Each scene reads in two seconds: one clear focal point, headline legible at phone size.
2. Nothing cut off, overlapping, cramped against its neighbour, or sitting in the caption zone.
3. What is on screen matches what the voice says at that moment (check frames at cue times).
4. Facts and numbers exactly match the brief.
5. Consistent: same kicker / headline / accent pattern as the other scenes and other videos.
6. No dead or half-empty frames; nothing distracting moving at once.
7. Captions at most two lines, no orphan words, readable on the dark scene too.
8. The last frame holds the takeaway long enough to read.
9. Highlight boxes sit exactly on the part of the image being narrated (check a frame at each `focus` cue).

**Fix loop:** fix the cause, then run the same commands again, in order: `narrate`, `dub` for each language, `render`, `qa`, `player`, `package`, up to 3 rounds.
The engine re-does only what changed: `narrate` voices the changed scenes, `render` captures the scenes whose picture or timing changed, `player` and `package` keep every chapter or file
whose record still matches, and each step prints what it made and what it kept. `tracks` runs inside `render`. A length change moves every scene after it, so it
changes the progress bar and the loudness of the whole video: expect every chapter file to be made again then; a change that keeps the length
(on-screen text, a colour) re-does only the changed scene and its chapter. Pass `--full` to any step when in doubt: it ignores the record and makes everything again.
The reuse check in `qa` captures up to 3 kept scenes again and compares every frame with the record. If it fails, a kept scene no longer matches its source:
run `lv.py render DIR --full` (then `qa` again) and tell the owner a record was stale. The first fix of a lesson made before the cache existed (no `.lvcache/` folder) is a full run.
Add "Review notes" to `qa.md` (what you found and changed).

## 8. Deliver

Only when lint has 0 FAIL, `qa` passes and the visual checklist passes (else say plainly what is wrong). Hand over `video.mp4` (all languages as audio tracks, subtitles switchable in each language),
`thumbnail.png`, the `captions.srt` /
`captions.vtt` of each language, `storyboard.md`, `qa.md`, and the **player page**: `lv.py player DIR` writes
`DIR/player/` (the review copy: one silent `picture-c<n>.mp4` and one `voice-<lang>-c<n>.mp4` (audio only; Artifacts do not serve `.m4a`) per chapter, so every file stays under the Artifact limit of 15 MB,
`poster.png`, `sizes.json` with every size, `index.html` with the subtitles inlined, and `video.html`: the same player as ONE self-contained file with every medium inlined, which plays in a sandboxed preview and from disk with no fetch; from this skill's `design/player.html`). Captions are off until the viewer turns on CC; the viewer picks the caption language and the spoken language separately. The player shows
YouTube-style chapters (marks on the seek bar, a chapter list, `[` and `]` for previous and next chapter), keeps the speed, voice and CC menus,
remembers where the viewer stopped in the browser (per lesson, offers "Resume from m:ss", marks the lesson watched at 90 percent) and plays the chapter files one after the other.
The Claude app cannot switch MP4 tracks,
so publish `player/index.html` as an Artifact with the other player files as `files`; republish new
versions to the same URL (read it first). One publish takes at most 64 MB: for a longer lesson, publish in several calls to the same url.
**Phone export:** `lv.py phone DIR` writes `DIR/phone/` for the iPhone file preview (AirDrop, Mail, Files), which runs no script: `video.mp4` (H.264 High@4.0, crf 31, `tune animation`, faststart, the first voice as mono AAC, no subtitle or data stream; about 7 MB for 4 min at 1080p), `voice-<lang>.m4a` for every other voice, `poster.jpg`, and `lesson.json` (chapters and subtitle cues). `/tldr`'s layered pack embeds it. Never put a `<track>` in the markup of any player: the preview then refuses to play the video; keep cues as data and add them by script (`design/player.html` already does).

**Reader package:** `lv.py package DIR` writes the lesson as reader files only to `<media>/videos/<slug>/l<n>/` (`<media>` is the second argument, else `LV_MEDIA`, else the theme's `media_env` or `media_root`; with none of them the step stops):
`picture.mp4` (silent, about 300 kbit/s), `voice-en.m4a`, `voice-pt-PT.m4a`, `voice-es.m4a` (64 kbit/s, only the voices that exist) and `lesson.js`
(registers the lesson on the theme's lessons global, `LV_LESSONS` by default: title, lesson N of M, kicker, source, source-checked date, chapters with start times, file names per voice, the pending flag,
and the subtitle cues inline; the same data is also written as `lesson.json` for tools). The page that plays it must load `lesson.js` with a `<script src>` and the media by
relative `src`: a page opened from disk (`file://`) cannot fetch, XHR or `<track src>` sibling files in Chrome and Edge. The masters (`video.mp4`, script, brief, `qa.md`,
`timing.json`, transcript, the review player) go to `<media>/video-masters/<slug>/l<n>/`, never into the package. Lead with the player link and the video; one line on length, voices
and anything you could not fix. Offer one obvious next video, not a list of options.

## Notes
- Byte-exact checks: the English voice (Kokoro), the stills and the decoded frames are the same on every run; the Spanish voice (Piper) and the x264 picture encodes are not (seen on two runs of the same lesson). Compare those by length, loudness and decoded content, never by hash.
- Re-skin: write or pick a theme pack (a repo's `.claude/video-themes/` or a path); never edit `components.css` for one brand. Switching theme on a project: `init DIR --theme X`, then set `window.LV_BRAND` in scenes.html as it prints.
- Word-exact sync is estimated from sentence timing (about ±0.2 s). If a cue lands visibly early or late,
  move the `[[cue]]` one word or add `+0.2` / `-0.2` in `data-in`.
- Chromium: the file in `PW_CHROMIUM` when it is set, else `python3 -m playwright install chromium`.
  "LV Sans not loaded": `_ds/fonts` missing, re-run `init`.
