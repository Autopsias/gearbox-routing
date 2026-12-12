# Gotchas — observed, dated

- **2026-12-09, the first layered pack (v07, built by hand).** Its door maps,
  key-frame times and chart checks were typed for one case. `build_pack.py`
  now derives the doors from the ledger and the frames from the video
  chapters. A doc-to-doc door (the brief to the note) needs a ledger whose
  rows point into the deeper document and `data-claims` on the brief's
  sections; without them that level has no doors. Reading times are word
  counts at 230 words a minute; set `"mins"` on a level to override.

- **2026-12-08, an exec explainer review.** Two blind reviewers and the jury
  capture found that every hand-drawn figure failed somewhere: a timeline that
  looked to scale and was not, two measures on one bar, grey 13px notes at
  4.26:1 on cream, dark text on orange at 4.18:1, no source line, and no way
  to reach the full document. The kit (`assets/explainer.css`,
  `scripts/figures.py`) and `scripts/embed_full_doc.py` replace the hand work.
  In the Claude app preview (a sandboxed frame) a download does nothing and
  Chrome shows no PDF in a frame, so "Open it here" shows page images.

- **2026-12-08, v03 of the same explainer.** The click test found that the
  "Owners and timing" link and the skip link did nothing in a sandboxed blob
  frame (the Claude app preview); only the full-document link had a script.
  `embed_full_doc.py` now scrolls every in-page link. The jury capture also
  reported "invisible focus" on two stops: its frames were taken during the
  page's smooth scroll. A re-check with the scroll finished showed the outline
  on every stop. Re-check that result before you fix it.
- **2026-12-08, v03, round 2.** Codex and the blind reviewer split well: Codex
  caught the scale faults (bars with no stated full length, a timeline label
  that promised a true scale), the Claude reviewer caught a ring number that
  touched its ring. Both reported a 5% stack segment with no printed value;
  figures.py now prints any segment under 8% below its bar. The reviewer's
  "text under 12px" was wrong: a DOM measure found none outside the PDF icon.
- **2026-12-08, v03.** The jury measured a 19px-high topline link on the
  phone and no hover change; `.topline a` now has a 32px box and a hover.
- **2026-12-08, v03, round 3.** The blind reviewer read the timeline marker
  "time gap" as placeholder text, a blocking finding. The marker now says
  "later". Its contrast and logo claims failed the check: the jury measured 0
  contrast faults, and the overlapping letters are the brand logo.

- **2026-10-17 — Chrome headless prints noise.** `render.sh` uses Google
  Chrome's `--headless=new`. It writes "Trying to load the allocator multiple
  times" and two `task_policy_set` errors to stderr on every run and still
  produces the file. Judge by the output file, not the log. About 7 s a render.
- **2026-10-17 — system Python has no Playwright.** video-creator's `lv.py`
  imports Playwright. On this Mac the system `python3` lacks it; the plugin's
  own environment at `~/.cache/video-creator/venv/bin/python` has it and the
  voice models. Run `lv.py` with that interpreter.
- **2026-10-17 — the poster footer fell off the page.** The first poster
  put the ask below 1600 px; the audit and the gate both passed and the PNG
  had no footer. Only reading the PNG caught it. Tighten spacing, never the
  canvas: a taller image breaks the 3:4 preview on a phone.
- **2026-10-18 — themes need the gearbox video-creator skill.** An older
  plugin copy has no theme names. When `lv.py themes` is not a command, the
  skill is old or missing: do not render, and say so in the delivery message.
- **2026-10-17 — Marp is not on PATH.** brand-tools's Marp mode needs `marp`;
  only an npx cache copy exists (`~/.npm/_npx/*/node_modules/.bin/marp`,
  4.1.2). Run it with `--no-stdin`, or it waits on standard input and hangs
  until the tool timeout. Its PDF export timed out too: render `deck.html`
  with `render.sh pdf` instead. Set `CHROME_PATH` to Google Chrome.
- **2026-10-17 — Homebrew ffmpeg has no `drawtext` and no `subtitles`
  filter.** `lv.py stills` writes every frame, then crashes building the
  labelled contact sheets; `lv.py render` writes `video.mp4` (64–99 s for a
  two-minute video). Build the contact sheets with `xstack` and no labels.
  (Since 2026-12-08 render never burns captions in, so the old failure on
  the captioned copy is gone.)
  `lv.py qa` crashes the same way before it transcribes anything; until the
  plugin is fixed, run it with a shim `ffmpeg` first on `PATH` that strips
  `,drawtext=…` from its arguments and execs the real binary.
- **2026-10-17 — `ledger_check.py` on a `.srt` reports every timestamp.**
  Check the caption TEXT (drop the `-->` lines and the cue numbers), and
  expect the ask to fail there: captions split it across cues, so check it
  on the final scene's frame instead.
- **2026-10-17 — NotebookLM is not in the chain.** `nlm login --check` fails
  when logged out, its video has one fixed style, no branding and no
  line-by-line script edit, and the free tier allows three videos a day. Those
  limits are why the video route is video-creator. Reach for `nlm-skill` only
  when the user asks for NotebookLM by name.
