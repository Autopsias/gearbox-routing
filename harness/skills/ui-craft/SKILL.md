---
name: ui-craft
description: Designs, builds and reviews user interfaces of every kind — web apps, sites, landing pages, dashboards, HTML reports and artifacts, the pages eli5 and plan-builder render, and product mock-ups or animated demo scenes — on Benji Taylor's Stageshow design rules, a frame-only checklist, a box-fit checker, two blind reviewers (Claude and Codex) in rounds, and a direction review that compares an app's structure with outside products, kept current through a pinned vendored copy. Use when building or changing any UI, page or screen, when asked to review a design, UX or layout ("does this look right", "it feels busy", "clean up the layout", "review the UX", "check it on mobile"), when asked whether a page needs a redesign or for design inspiration from other products, when screenshots of a UI need judging, or when asked for a product mock-up, demo frame, hero animation or faux UI. Not for a chart on its own (dataviz).
---

# ui-craft

Design rules and a review method for any UI, taken from Stageshow and read in place, so each
re-pin of upstream brings its improvements. Paths used below:

- `K` = `~/.claude/skills/ui-craft` (this skill)
- `V` = `$K/vendor/stageshow` (the pinned upstream copy; read it, never write in it). If it is
  missing, run `bash $K/scripts/fetch_vendor.sh` once: it downloads the pinned commit and checks its hash
- `W` = the work copy with npm packages: `W=$(bash $K/scripts/stage.sh)` (about 10 s the first
  time per pin, then instant)

Codex reads the same paths: its skill mirror copies `scripts/` and `references/`, not `vendor/`.

## Pick the mode

| The request | Mode |
|---|---|
| Build or change a real page, app screen, HTML report or artifact | BUILD, then REVIEW |
| Judge an existing page, a deployed site or screenshots | REVIEW |
| Is this the right structure: the first review of an app, after a big feature, the owner says a page feels busy or wrong, a structural finding, or about once a quarter | DIRECTION, then BUILD and REVIEW |
| A screen prototype for a specification or a plan (kind `screen`, `~/.claude/references/prototyping.md`) | DIRECTION on the key screen; REVIEW each direction before the owner sees it; BUILD the pick as a page that works, REVIEW, then the AI user of the method; the owner last |
| A slide deck (Marp, PDF or PowerPoint) | REVIEW, read through the "Slide decks" section of `real-pages.md` |
| A product mock-up, demo frame, faux UI, hero or loop animation | DEMO |
| "Stageshow has an update", or the Monday notification | UPSTREAM |

A project's own design system wins on tokens and components; these rules decide how to use
them. On a claude.ai Artifact, `artifact-design` owns the page contract (title, theme tokens,
allowed CDNs); this skill owns the craft and the review.

## BUILD

1. Read `$V/references/craft.md` in full, then `$K/references/real-pages.md` (how each rule
   reads on a real page, and what real pages need that Stageshow does not cover).
   When building interactive HTML/CSS/JS primitives (dialogs, popovers, forms, dark mode, focus
   or accessibility), query `DISABLE_TELEMETRY=1 npx -y modern-web-guidance@1.0.4 search "<2-5 words>" --telemetry=false`
   and `retrieve <id>` before writing custom JS/CSS (trial due 2026-12-31, worth-adopting ledger
   row 2026-12-09; keep `~/.mwgrc` `{"telemetry": false}`).
2. Build. Put the heaviest marks on the page's next action, say each state once, and give
   the phone its own layout.
3. Run REVIEW steps 1 to 3 and fix the largest visible failure first; repeat. Never report
   that a page looks right from its code.

## REVIEW

```
- [ ] 1. Frames: shoot.mjs, the jury capture and states.mjs, every changed page, 1366 and 390, real seeded state; then every route into the changed part (menu entry, next-step button, in-page link): click it and note where it lands
- [ ] 2. Box fit: layout.mjs on each page at both widths; opening time: open_time.mjs on each page that a server makes
- [ ] 3. Self-check: read report.json and the states.mjs findings, then answer verify.md, as real-pages.md reads it, from the frames
- [ ] 4. Two blind reviewers: the ui-craft-reviewer agent and Codex get the rules and the frames, nothing else
- [ ] 5. Open the frame for every claim; drop what the frame does not show
- [ ] 6. Mark each surviving finding new or known (the design ledger, earlier reviews, decisions)
- [ ] 7. Show marked pictures first (mark.py), then the list: blocking, then polish
- [ ] 8. Rounds: after the fixes, re-shoot what changed and repeat 4 to 7 until no new blocking finding (at most 3)
```

1. `node $K/scripts/shoot.mjs --stage "$W" <url|file> --out <dir> --name <page> [--init seed.js]`.
   It writes `<page>-<width>.png` (full page) and `<page>-<width>-top.png` (first screen), and
   prints screens, words, horizontal overflow, fixed parts and `SPLIT WORDS` per width (also in
   `<dir>/shots.json`). A split word is a word that breaks in the middle ("Correc tions"): make its
   column wider. `layout.mjs` does not see it. For a whole app, `--crawl` follows every same-origin link from the start
   page and shoots each screen (`--list` prints them first); `--pages "#a,#b"` names them. Menus,
   pop-ups and toggles need the in-app browser: serve the build with `preview_start` (it cannot
   open `file://`), on `127.0.0.1` when `localhost` holds someone's saved state. A page with stored
   state (a reader's progress, a signed-in view) gets an `--init` script that seeds realistic
   data: placeholder state hides overlap and clipping. Never sign in with real credentials;
   build the page locally instead.
   Then two more captures per page, into one scratch folder `S` (an absolute path with no
   CLAUDE.md in it or in any parent folder up to `/`; check with a find-up loop before shooting;
   the session scratchpad under `/private/tmp` qualifies). A CLAUDE.md beside a frame can still
   load into an omitClaudeMd agent that reads it: s03's subfolder arm (ARM3 in
   `scripts/probe_reviewer.sh`) measured that the agent followed the rule of a CLAUDE.md in the
   folder it read from.
   - Jury capture: pass a URL, never a bare file path (`file://` absolute, or serve the folder
     with `node $K/vendor/jury/serve.mjs`). Run it from the work copy with an absolute out
     folder, one folder per page, because shoot.mjs deletes the PNGs in its out folder and
     overwrites report.json: `cd "$W" && node $K/vendor/jury/shoot.mjs <url> --out S/jury/<page>`.
     It costs about 2 minutes per page; run it with `run_in_background`. On a page with stored
     state its report shows the first-visit view. In Codex, run `bash $K/scripts/fetch_vendor.sh jury`
     first, or say that the capture was skipped.
   - `cd "$W" && node $K/scripts/states.mjs <url> [--init seed.js]`: dead links and text
     painted under another element, at both widths. Exit 0 nothing found, 1 findings, 2 not checked.
   - Append one line per page to `~/.gearbox-state/skills/ui-craft-measured.ndjson`: date, page, a11y
     measured, partial or skipped, and the states.mjs exit code.
2. `cd "$W" && node scripts/layout.mjs <url> --width 1366`, then `--width 390`. It checks three
   things only: a control shorter than its text and padding, text against one edge of a
   control, and content eating a clipped container's bottom padding. "no-issues-detected" is
   not visual approval; exit 2 means "not checked".
   For a page that a server makes, also run
   `cd "$W" && node $K/scripts/open_time.mjs <changed url> <other urls>` with `run_in_background`:
   it waits 150 s, then opens each page twice, 10 s apart; the slower time counts. A page over 1 second is a blocking finding, and the
   report gives the time. NEVER report a load time from repeated loads only: a cache hides the slow
   first one (2026-12-30, Run Board: 0.01 s in the report, 2 to 7 s for the owner). Make `--pause`
   longer than the caches of that server. Exit 2 means NOT MEASURED.
3. Read `S/jury/<page>/report.json`: `a11y` (contrast with ratios), `keyboard` (`skipLinkFirst`,
   `noVisibleFocus`), `hover` (`noHoverChange`, `colorOnly`), `reduced` (`hiddenText`,
   `moving`), `mobile` (`vitals`, `smallTargets`), and the states.mjs findings. A measured
   fault is a finding with no reviewer needed. An `a11y` field that says `skipped`, or states.mjs
   exit 2, means NOT MEASURED: say so in the report, and measure contrast on the frame pixels as
   before; never read it as no fault. Axe runs in one browser context only (the reduced-motion
   desktop view, `references/upstream.md`): name that view as the measured one, and the other views
   as contrast NOT MEASURED by axe. A positive `contrastNeedsReview` count is partial coverage:
   judge that text on the frame pixels, or report its contrast as NOT MEASURED. Then answer
   `$V/references/verify.md` from the frames, read through `real-pages.md`. Stop self-checking
   when the frame stops changing and go to step 4: a fresh eye.
4. Copy `review.md`, `craft.md`, `verify.md` and `real-pages.md` and every frame (the jury
   frames `h-`, `k-` and `r-` too) into `S`, and give the reviewer only those copies: a file read
   at its skill path can load path-scoped rules or a CLAUDE.md there. Dispatch the
   `ui-craft-reviewer` agent (blind: it starts without CLAUDE.md), not a fresh Sonnet agent. Its
   prompt names the four copied rule files, the frame paths, and one line on what the page is for
   and who reads it. It never gets the
   builder's plan, reasons, code or earlier reviews. Over about 40 frames, split the app into
   areas, one reviewer each, all dispatched at once. Ask for every finding the frames show,
   ranked, each with the frame file, the place in frame pixels, the rule quoted, a one-line
   fix, its severity (blocking, polish or structural: the Severity section of
   `real-pages.md`), and what it could not check. A cap on the count only moves the rest to
   the next review. At the same time, give Codex the same prompt and frames:
   `bash $K/scripts/codex_review.sh <brief.md> <answer.md> <frame.png>...`. A finding both
   models report is strong; one that only one reports gets a closer look in step 5. Codex has no
   `ui-craft-reviewer`: in Codex the first reviewer is skipped and the report says so, as it does
   when the second model is skipped. The Codex reviewer of `codex_review.sh` still loads its own
   AGENTS.md, so "two blind reviewers" means one blind Claude reviewer and a Codex reviewer.
5. Open every frame a finding cites and look at the place. Keep a reviewer's finding only if the
   frame shows it. Keep a measured finding when `report.json` or the states.mjs output reproduces
   it, even when no frame shows it.
6. Match each finding against the project's design ledger first (the Design ledger section
   of `real-pages.md`; create it on the first review), then read the project's earlier design
   reviews (its memory notes, docs or issues) and mark each finding new or known. Report the
   known ones as one line, not as news. Then check each new finding against the decisions on
   record (the project's CLAUDE.md, decision notes, and a
   test that asserts the very behaviour): a finding that contradicts one goes to the owner
   as a question, never into a fix brief.
7. Write a spec (format in the script's docstring) and run
   `uv run -q --with pillow python -I $K/scripts/mark.py <spec.json> <out dir>`. Send the
   pictures (SendUserFile, display render) before the text. Each picture: one finding, a red
   box on the fault, green dashes where it should align. List the blocking findings first,
   then the polish list (still reported, ranked; the owner decides). A structural finding is
   never put in a fix brief: offer the owner a DIRECTION review for it. Add every new finding
   to the ledger.
8. After the fixes land, re-shoot the changed pages and the pages that share their parts
   (step 1), and run steps 4 to 7 on them with fresh reviewers. Re-run the jury capture
   (`run_in_background`) on every page in rounds 2 and 3 when a shared stylesheet, script, layout
   or token file changed, or when the effect is unknown; reuse `report.json` only for a page none
   of whose inputs changed. A fix often makes a new fault;
   this round is where it shows. Stop when a round adds no new blocking finding, or after 3
   rounds, and report what is still open in the ledger. Polish findings never keep the rounds
   open.

## DIRECTION

It asks the question the craft review does not ask: is this the right structure for the
page's job? It keeps every craft rule: after the pick, BUILD and REVIEW the chosen direction.
Read `$K/references/direction.md` for each step.

```
- [ ] 1. Jobs: one line per page: what it is for, who reads it, its one next action
- [ ] 2. Frames: REVIEW step 1 on the key pages, 1366 and 390
- [ ] 3. References: 3 to 5 outside products that do the same job (Exa or web search, public pages only)
- [ ] 4. Two blind reviewers: the structural brief to the ui-craft-reviewer agent and to Codex at the same time
- [ ] 5. Directions: 2 or 3, each with a mock-up of the key page at both widths
- [ ] 6. The owner picks; record the pick as a decision; then BUILD and REVIEW
```

## DEMO

Stageshow itself is the method: read `$V/SKILL.md` and follow it, with two changes. Work in
`$W`, never in `$V` (upstream's `npm install`, `npm run dev` and its `examples/<yours>/`
scratch folder all write into the folder they run in). Serve the preview with
`cd "$W" && node node_modules/vite/bin/vite.js playground --config playground/vite.config.ts --port 5199 --strictPort`
in the background (upstream's `npm run dev` goes through `portless`, a local proxy), then film
from `$W`: `node scripts/film.mjs "http://127.0.0.1:5199/?capture=<example>" --select '#example' --still --gate --out <png>`.
Stop the server when done.

## UPSTREAM

Follow `$K/references/upstream.md`. Never apply an update in the middle of a task; finish on
the pinned copy and report the update.

## Gotchas

- **2026-11-16, your-workspace AI strategy deck.** One big number among three looked like emphasis to the
  first reviewer (D-016, made larger) and like a mistake to the next fresh reader (D-042, made
  equal again). Parallel numbers stay the same size; say in words which one matters. Text size
  needs no argument either: your brand skill's layout check fails any text under 12px and any sentence
  under 16px, so run it before the reviewers.
- **2026-11-16, your-workspace AI strategy deck.** Three rounds of two reviewers argued by eye about
  white text on orange, blue and green. One pixel measurement settled it (3.13, 3.91, 4.14),
  and a check in the deck build now fails on it. Measure contrast in round 1, before the
  reviewers. The reviewer also called the brand logo's overlapping letters a fault: check a
  brand asset before you report it.

- **2026-11-07, example-site trial.** The blind reviewer was right on 12 of 15 claims. Three failed
  the frame check: it guessed a phone inset (12px called "cut tight"), called a quote bigger
  than the title, and read a sticky sidebar in a full-page shot as a seam. Step 5 exists for
  this. A full-page shot draws fixed and sticky parts once; judge them on `-top` frames.
- **2026-11-07, example-site fixes.** "The executive page is missing from the menu" was a
  deliberate October decision, guarded by a UAT case. The fix reversed it and edited the test
  to match; the owner caught it at merge time. Step 6 now checks decisions, not only reviews.
- **2026-11-07, example-site full review.** 3 reviewers, 40 claims: 12 new findings confirmed,
  about 20 already known, 1 wrong (a phone frame's 2x pixels read as CSS pixels: "28px text"
  was 16px), 3 too small to check. Measure what a frame cannot show in the browser:
  table overflow, tap sizes and contrast each took one script there. Since 2026-12-05 the jury
  `report.json` (`a11y`, `mobile.smallTargets`) measures tap sizes and contrast: read it first.
- **2026-11-07, example-site trial.** 9 of the 15 findings repeated the project's earlier reviews.
  Without step 6 the owner gets old news as new.
- **2026-11-07, example-site trial.** The owner asked for pictures, not prose: "you need to explain
  all these points visually, show me instead of telling me". Step 7 is not optional.
- **2026-11-07, build.** Auto mode refused Stageshow scripts run from a raw download. From the
  work copy it refused `node $W/scripts/layout.mjs <url> --report <file>`, the same command
  with `| grep` after it, and a heredoc plus `node` in one call; it ran
  `cd "$W" && node scripts/layout.mjs <url> --width <n>` and a plain `node shoot.mjs ...`.
  If a run is refused, say so and give the owner the exact command; do not hunt shapes.
- **2026-11-07, build.** The first planted faults (a 2px-padded card, a clipped button)
  passed `layout.mjs`: they are outside its three rules. A clean run proves only those rules.
  It also has no `--init`, so on a page with stored state (example-site) it checks the
  first-visit view, not the seeded one in the frames.
- **2026-11-08, example-site third run.** 4 reviewers, 60 claims: every reviewer filled the old
  cap of 15, and 10 claims were new. Five craft runs (example-site PRs #198 to #202) made 39 fixes
  and no structural change; the structural changes came from the owner's own complaint. Two
  of the ten fixes in the third run made a new fault. Steps 4 and 8 and DIRECTION exist for
  this.
- **2026-11-08, two-model test.** On one phone frame, asked the structural question, Codex
  and a fresh Sonnet agent named the same problem (the tutor blocks above the week's items)
  and the same pattern (a Duolingo-style path). The question found it, not the model; the
  second model confirms it.
- **2026-11-08, Codex.** `--image` takes several files: a prompt after it is read as a file
  name, and Codex stops with "No prompt provided via stdin". `codex_review.sh` puts the
  prompt first. It prints nothing while it works: 299 s on a 3-frame craft brief, 85 s on a
  7-frame structural brief. Run it with `run_in_background` and read the answer file.
- **2026-11-08, first example-site DIRECTION run.** Codex and Sonnet named the same structural
  problem on all three pages. Both also caught a brief error: it said "white belt" for a Home
  frame that showed a 2nd dan reader. Name the seeded state of each frame in the brief.
- **2026-11-15, example-site examination steps.** Two review rounds read crops of the changed
  section with the sidebar cut off, and passed it. The owner then found that the menu entry
  above it opened the form under the examination, and that no belt had a menu entry for its
  examination. Before step 4, click every route into the changed part and measure where it
  lands (pixels from the top, section open or closed), on both widths; give the reviewers one
  frame with the navigation in it.
