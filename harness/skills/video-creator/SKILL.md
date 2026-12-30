---
name: video-creator
description: Makes narrated MP4 explainer videos with soft subtitles (never burned in), in a modern, hybrid or street style, fact-checked before render, (1 to 4 minutes) or, in lesson mode, 10 to 20 minute chaptered lessons that cover a whole source, from a lesson, article, web page, PDF, notes or a topic, on the Dojo design system in the style of the repo it is made for (a theme pack found by name; neutral when there is none), with free voice-over in English plus optional Portuguese (Portugal) and Spanish (Spain) audio and subtitle tracks, chapters in the MP4, a reader package and a self-review loop before delivery. Use when the user asks for a video, explainer, animated summary, lesson video, full lesson or narrated walkthrough.
---

# Video creator

Makes a narrated MP4 with switchable subtitles, checked facts and a review page. The voice comes first, and every picture appears on the word that names it.

`LV` means `python3 ${CLAUDE_SKILL_DIR}/scripts/lv.py` (in chat, `scripts/lv.py` beside this file).

## Pick the route

| The request | Route |
|---|---|
| A video of any length: explainer, opener, summary, business case, or a lesson of 10 to 20 minutes | **Film route**, below |
| A video set in one street or site (the street style), or one led by a drawn figure | [HAND.md](HAND.md): the model writes each scene |
| A theme pack for a repo or a brand | [HAND.md](HAND.md), "Theme packs" and "Make a theme for a repo" |

## Film route

Two small files describe the video: `film.json` (story, words, facts) and `set.py` (one place and its objects, made for this content). One command does all the rest. The owner chose this: "What I want is for those elements that are being used in the video to be created depending on the context of the video". Costs: [FILM.md](FILM.md), "What it costs".

- [ ] 0. **One video, one new session.** In a long session each step reads the whole conversation again: that was 54% of the $19.53 of the first full lesson.
- [ ] 1. **Settle five things** in one message to the owner, or take them from the request: who watches, the one takeaway, the length (default 90 s; a lesson 10 to 20 minutes), the theme (a brand pack, else neutral), and how much story: `clear`, `case` or `film` ([STORY.md](STORY.md), "How much story"). Every video has some; propose the level and the one real case yourself.
- [ ] 2. **Dispatch the `video-maker` agent** with: the source path, an empty project folder, those five things, and what the video must not say. For a lesson of a course, add its `lesson` block (HAND.md, "Lesson mode"). It writes `film.json` and stops when only the set is missing. Do not write the film in this session: every call here reads the whole conversation again, and that was the largest cost of a video.
      Without that agent (an older deploy, Codex), read [FILM.md](FILM.md) and do its steps yourself.
- [ ] 3. **Dispatch the `set-designer` agent** with the project folder. It builds the place and the scenes in `set.py` and looks at them ([SET.md](SET.md)). Its work goes into the strong scenes; the quiet ones come from ready parts. A lesson of more than 12 own scenes: one `set-designer` for each chapter, all dispatched in the same message, each with its scene ids and its own file (`set.py`, `set-2.py`, ...). Put the main object of the case into every prompt in the same words. Never send this work to Haiku ([FILM.md](FILM.md), "What it costs"). The next video of a course gets its own place and main object too; only the light, the letters and the ready parts stay the same. Look at `DIR/set.jpg` yourself: too many things in one view is the most common fault.
- [ ] 4. **Check the sense before the owner sees it.** Read `film.json` (about 2 pages): does any scene say something that the owner would call wrong, also when the source says it? On 2026-12-13 two such mistakes reached the finished video.
- [ ] 5. **Design review, before the owner and before the long drawing.** Run `LV set DIR`: its `CHECK` lines must be gone. Then give `DIR/set.jpg` to one blind `ui-craft-reviewer` (/ui-craft, REVIEW step 4) with [REVIEW-RULES.md](REVIEW-RULES.md) and the question "which scenes look the same, which cannot be read on a phone, which look childish or cheap?". Send what it calls blocking to the same designer in one message. A scene that stays weak after that goes to a new `set-designer` with `model: opus`, for that scene only (owner). The review costs about $0.30 and 2 minutes. The first full lesson went without it: two reviewers then gave it 3 of 10 for variety, after 67 minutes of drawing.
- [ ] 6. **Show the draft:** `LV make DIR --draft` in the background, then `DIR/draft/index.html` (SendUserFile or `orca file open`) and wait. The owner checks story, facts and look one time, on the draft. Send their notes to the same agent (SendMessage), and show the new draft with `LV make DIR --draft --seen`: the page names the scenes that changed since the draft that the owner saw, with the old picture below the new one. Leave `--seen` out when the owner did not see the last draft. An electric mobility video needed 10 finished versions because this step was missing.
- [ ] 7. **Final:** say how long the drawing takes ([FILM.md](FILM.md), "What it costs"), then `LV make DIR --approve "<name>: <their words>"` with `run_in_background`. Only with the owner's real words. Unattended: deliver the draft page and stop.
- [ ] 8. **Deliver** `video.mp4` and `player/video.html`. Say what `qa.md` marks as WARN, and what you did not check (you cannot hear the voice).

Never repair a video by hand after `make`: change `film.json` or `set.py` and run it again. Only the changed scenes are drawn again.

## Rules for every video

- [STORY.md](STORY.md) holds the story rules, [REVIEW-RULES.md](REVIEW-RULES.md) the owner's standing rules; paste the second into every reviewer brief.
- While a deliverable video is being built, do not change engine, lint or skill files. Deliver first, then change the skill on a branch.
- The engine is brand-neutral. A brand lives only in its theme pack.
- Captions are never burned into the final video.
- First use on a machine: `bash ${CLAUDE_SKILL_DIR}/scripts/setup.sh`. It makes a Python environment: run the program with that one. Scenes with your own objects are tested on macOS only. The studio look also needs Blender (`brew install --cask blender`); without it, set `"look": "flat"` in `film.json`.
