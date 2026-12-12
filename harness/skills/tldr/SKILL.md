---
name: tldr
description: Turn one or many long, complex sources (a report, a paper, a contract, a folder of documents, URLs, transcripts, a codebase, knowledge-base notes) into a decision-ready executive TL;DR — a layered pack (one HTML file that stacks the video, slides, short version and full document by depth and plays in the iPhone file preview), a one-page brief, an eli5 visual explainer page, an infographic PNG, a branded deck and, only when asked, a narrated video, all built from one claim ledger so no output can disagree with another. Use when the user types /tldr, says "tldr", "the short version", "summarize this for the exec team / board / my CEO", "what do I need to know from these documents", "explain this so leadership gets it", "make a video that explains this", or drops a stack of long documents and asks what they mean. Not for a one-paragraph summary in chat (answer directly), not for a single how-it-works page with no decision attached (eli5), and not for checking a finished board pack before it travels (trust-run).
effort: medium  # synthesis and orchestration; eli5, brand-tools and video-creator carry their own rules
---

# tldr

One read, one ledger of claims, one spine. Then every output — brief, page,
poster, deck, video — is rendered from that same spine, so a number or an ask
can never differ between the memo an executive reads and the video they watch.

This skill is a thin orchestrator. It owns three things nobody else does:
the **claim ledger** (what the sources actually say, with provenance), the
**executive brief** (decision first, one page), and the **consistency gate**
across outputs. Everything visual it delegates:

| Output | Delegated to | What tldr hands over |
|---|---|---|
| Explainer page (HTML) | `eli5` skill for the story; `assets/explainer.css` + `scripts/figures.py` for the page and its charts | ledger, brief, storyboard, audience |
| your-workspace deck (PPTX or interactive HTML) | `brand-tools` skill, Marp mode | brief, storyboard as claim headlines |
| Narrated video (MP4) | `video-creator` skill | `brief.md`, storyboard as the script arc |
| One-page brief (PDF, DOCX) | `scripts/render.sh` | the brief as HTML and Markdown |
| Infographic poster (PNG) | `scripts/render.sh` + eli5's `svg_text_audit.py` | one poster HTML |
| Layered pack (one HTML) | `scripts/build_pack.py` + `assets/pack/`; video from `lv.py phone` | every rendered output, the ledger |

Sources: $ARGUMENTS. With no source given, ask for one and stop.

## Process at a glance

1. Gather and read every source. Chunk only when you must.
2. Write the claim ledger — `references/claim-ledger.md`.
3. One question call: audience, outputs, the ask, does it travel.
4. Write three candidate spines; pick one.
5. Write the brief — `references/brief-template.md`.
6. Storyboard once; render each chosen output from it; stack them into the layered pack.
7. Run the consistency gate; review if it travels; deliver.

Copy this checklist into your working notes and tick it as you go:

```
[ ] every source read or extracted; count of words and documents noted
[ ] ledger.md: every claim has id, type, source, locator; conflicts logged
[ ] one question call made (audience / outputs / ask / travels)
[ ] three spines written, one chosen, reason stated
[ ] brief.md body under 300 words by the template's count command; every number carries a ledger id
[ ] storyboard.md: beats, each naming what the reader believes after it
[ ] page on assets/explainer.css; every chart from figures.py; no hand-written chart CSS
[ ] full document: embed_full_doc.py run on the page; pointer is the last line of the brief and the last deck slide
[ ] every page link clicked in a tab, a sandboxed blob frame and a srcdoc frame (references/full-document.md)
[ ] video only: story.md storyline approved by the owner before any scene; story check PASS before render; lint 0 FAIL (motion check included); watch-through on motion strips after; /ui-craft pass with no open blocking or major finding
[ ] outputs rendered; each checked by its owner skill's own gate
[ ] pack: pack_lint.py PASS with --ledger; pack_test.js ALL PASS in tab, blob, srcdoc and nojs
[ ] ledger_check.py: 0 findings; ask verbatim in every output
[ ] travels → eli5 two-pass review done; verdict recorded
[ ] delivery message: brief first, links, sources block, what is unverified
```

## 1. Gather and read

Put everything under `tldr-out/<slug>/` in the working directory, unless the
user names a folder. Copy or link the sources into `sources/` and list them in
`sources.md` with a stable id (`S1`, `S2`, …), title, date, author, format and
word count. The Read tool opens PDFs directly. For a URL, fetch it; for a
knowledge-base reference, pull the note with that tool and treat the note
as one source. For code, the source is the files you read, named by path.

Read until you can retell each source without looking. A one-shot summary
keeps the topic and drops the point; the figures, dates, exceptions and
conditions appear once each and are the first things compression loses. That
is why extraction (step 2) is a separate step from writing (step 5).

**When the pile is large** — more than about eight documents, or more than
about 60,000 words in total — do not read it all into one pass. Write a
per-source extract first (the ledger rows for that source alone), then merge.
This is the meta-summary pattern from Anthropic's own summarization guide, and
it also matches the research finding that hallucination rises with the number
of documents fed to one prompt. The merge step reads ledgers, not prose.

## 2. The claim ledger

Format and rules in `references/claim-ledger.md`. The short version: every
claim gets an id (`C01`), a type (fact, number, quote, assumption, estimate,
open question), the source id, a locator the reader can open (page, section,
timestamp, line), and the words of the source where a number or a ruled
wording is involved. Two sources that disagree get a row in the conflict log,
never an average. Anything the sources do not state is "not stated", not
inferred.

The ledger is the only place a later step is allowed to get a fact from.
Attribute first, then write: the brief, the page, the deck and the script all
cite ledger ids in their working drafts, and the gate in step 7 checks the
numbers against this file.

## 3. One question call

Ask once, with options, never an interview. Four things in the one call:

- **Audience.** Default: executive decision-makers. Other options: the
  technical team, non-technical staff, mixed. The audience changes the door,
  the cut and the analogy domain (eli5 carries that table); it never changes
  the facts. It also picks the video's look (step 6).
- **Outputs.** Checkboxes: brief (PDF and DOCX), explainer page, infographic
  PNG, your-workspace deck, video, layered pack. Default: the detailed brief, the page and the deck,
  plus the layered pack when `settings.json` has `"pack_default": true` (one setting, the
  owner's call; read it, never guess it).
  The poster and the video are off by default. Make the video only when the
  user asks for one in the request or ticks it here; when they tick it, say
  the render takes minutes, not seconds. (Owner rulings: 2026-10-17, a run
  that delivered only a 289-word brief and a page was called "appalling" —
  too thin to use; 2026-10-19, a video on every request is not wanted.)
- **The ask.** Propose the decision or action you read in the sources as the
  recommended default; let the user confirm, sharpen or replace it. The ask is
  the last beat of every output. If the user replaces it, re-do the spines.
  When the sources name no owner or date, the owner is the audience and the
  date is the meeting or deadline in the request; write "not stated" only
  when the request gives neither.
- **Travels?** Default yes: the outputs go to other people. Then the page runs
  eli5's two-pass adversarial review and every output ends on a sources block.
  "Just for me" skips the review, keeps the sources block.

Unattended, take every default — brief, page and deck, no video unless the request asks for one — and say so in the delivery message.

## 4. Three spines, pick one

A spine is one sentence: the claim plus the reasoning that carries it. Write
three different spines over the same ledger — for example the cost spine, the
risk spine, the timing spine — then choose one and write one line on why. Three
candidates cost two minutes and stop the first plausible framing from winning
by default. The chosen spine is the bottom line of the brief, the first beat of
the page, the title slide of the deck and the hook of the video.

## 5. The brief

Template, rules and a worked example in `references/brief-template.md`. The
shape: bottom line, situation in two sentences, three findings each with its
"so what", at most three options with one trade-off each, one recommendation
in the active voice, the ask with an owner and a date, the top risks, and what
happens if nothing is done. Under 300 words of body, counted with the one
command in the template — three eval runs each counted their own way, reported
282 to 329, and all three were over by that command. Every number carries its
ledger id in the draft; strip the ids only in the rendered copy and keep them
in `brief.md`.

That one page is the **summary, not the whole brief.** Deliver it as page 1
of `brief_detailed` (3 to 4 pages): the summary, then the tables the reader
acts on — every decision with its decider and date, the gates and dates, the
open questions with their working assumptions, the risks with owners. Render
it with `render.sh` as for the one-pager; a page count over 4 is fine when the
tables need it, but say so in the delivery message.

Write it in a neutral professional register, not in the user's own voice.
When the user wants it as themselves, hand `brief.md` to the `voice` skill
afterwards; do not blend the two.
`voice` and `video-creator` are optional companions: without `voice` keep the neutral register, and without `video-creator` skip the video and say so.

## 6. Storyboard once, render many

Write `storyboard.md` before any output: the chosen spine, then one line per
beat naming what the reader believes or feels after it and which ledger ids
carry it. Five to seven beats for an argument, three to four for a mechanism.
The brief's bottom line is beat one; the confirmed ask is the last beat. Every
output below is a rendering of this file, not a new act of authorship.

**Explainer page.** Load the `eli5` skill and follow it in full. Give it the
storyboard as its beats, the ledger as its source, and the audience from
step 3. eli5 owns the story, the words and the two-pass review. The page
itself is built on the kit, not written from scratch:

0. Give every beat its ledger ids: `<section class="beat" data-claims="C05 C06">`, the ids
   of its storyboard row. The layered pack builds its "go deeper" doors from them.
1. Inline `assets/explainer.css` verbatim as the page's `<style>` and follow
   the markup contract in its header (skip link, `<header class="mark">`,
   beats, `aside.close`, `p.src`). Add only brand overrides after it.
2. Write `figures.json` and run `python3 scripts/figures.py figures.json`.
   Paste its `<figure>` blocks into the beats. It computes every scale, so
   bars, ranges and years sit where their numbers put them. Draw a hand SVG
   (eli5's figure grammar and label rules) only for a shape the script has no
   kind for, and give it the same claim, unit and source lines.
3. Obey the figure rules below. The 2026-12-08 review found each one broken.

| Rule | Why |
|---|---|
| One title per figure: the claim as a sentence. The `unit` line names the measure and its basis ("undiscounted margin per € invested, to year N"). Never a second bold title inside the chart. | Two titles said the same thing seven times on one page. A bare "1.0" read as a return on investment. |
| Every figure has a `note`: its source and any rounding. figures.py refuses a figure without one. | No figure in v02 said where its number came from. |
| One measure per chart. A stacked bar shows shares of one whole; a rate goes in its own chart. | A mix chart printed rates at the end of share bars. |
| Two numbers are a `compare` or two `kpis`, never a bar chart. | A 9 bar beside a 1 bar with a whisker through it explained nothing. |
| A list with no measure is a list (`.recs` or `.cards`), not a diagram. Use `flow` only for a real order of steps. | Five outline boxes implied a sequence nobody had shown. |
| Colour has one meaning on the whole page: orange is the recommended option or our own number, brown is the comparison, blue is an estimate or a hypothesis. Name the meaning in a legend or the unit line. | Orange meant six different things in six figures. |
| A list of records with the same fields (proposals, owner, date) is `.recs`: title plus one meta line. Never a table that turns into cards on the phone. | Nine proposal cards repeated "Proposal, Owner, When" over two phone screens. |
| Mark a hypothesis once per group, in the lead sentence, not with a pill on each item. | Three "TEST" pills under a lead that already said "hypotheses". |
| Pick the kind by the question. Options with several measures each (pathways, scenarios) are `options`: one card each, one shared mini scale per measure, `pick` on ours. Two series on the same rows are `pairs`. A share of one whole is `share` (three rings maximum). A list with no measure and no order is `list`. | The full document's charts beat v02's on each of these shapes; the kit now draws them. |
| A bar's length must say what a full bar is. With no `max`, figures.py adds "the longest bar is the highest value, not a full scale"; with `max`, it requires `max_text` ("50% of sales"). | A 47% bar that filled its track read as near 100%; a 15.3% share filled its card. |
| A timeline's event list is spaced evenly; only the strip under it is to scale (figures.py labels it). Never write "true scale" in the unit line. | The unit said "years on a true scale" above an evenly spaced list. |
| A band on a `scale` gets its `text` (it prints inside the band). Point labels that sit close stagger on their own. | Unlabelled peer bands and two labels printed over each other. |
| When the source ends in proposals or asks, put them in one line near the top: `<aside class="topline">` after `.who`, with a link to the proposals beat. | Readers who stop after the first screen did not see the nine asks. |

4. When the user gives the full document (or one source is the full
   document), embed it as the page's last step, before the gate:

   ```bash
   python3 scripts/embed_full_doc.py tldr-out/<slug>/page.html full.pdf --title "<its title>"
   ```

   It adds a "Full document (PDF)" link in the header and a closing card with
   "Download the PDF" and "Open it here". A source that exists only as HTML
   becomes a PDF first: `bash scripts/render.sh pdf full.html full.pdf`. Read
   `references/full-document.md` for what works in which viewer and for the
   file size it adds. Run it from the page build script, as its last step, so a rebuild
   never drops the embed. Its script scrolls every in-page `#link` itself:
   plain `#links` do nothing in a sandboxed frame.

The page closes on the full-document card, then the sources block from
`sources.md`.

**Brief as PDF and DOCX.** Write `brief.html` (one A4 page, the template's
layout, system fonts, no external assets). Its `<style>` starts with
`assets/brief.css` inlined verbatim, then only brand tokens (for your-workspace:
`--accent:#FF5A00; --accent-ink:#B83F00` and the font). Never write the brief's
CSS from scratch: four hand-written briefs all failed the 2026-11-08 ui-craft
review on screen (no margin, mid-screen page headers, 3.1:1 table headers).
Follow the markup contract in the stylesheet's header. Then render:

```bash
bash scripts/render.sh pdf  tldr-out/<slug>/brief.html tldr-out/<slug>/brief.pdf
bash scripts/render.sh docx tldr-out/<slug>/brief.md   tldr-out/<slug>/brief.docx
```

Open the PDF and read it: one page, nothing clipped. A two-page brief has
failed; cut, do not shrink the font. When there is a full document, the last
line of `brief.html` is `<p class="fulldoc">` and the last line of `brief.md`
is `Full document: …` (template in `references/brief-template.md`), so the
DOCX ends on it too.

**your-workspace-branded Word brief.** `render.sh docx` gives an unbranded file. For a
your-workspace audience build the DOCX with the your-workspace-brand-docx builder (logo header,
Verdana, "Interno - Protegido", ©your-workspace footer). It needs the `docx` npm module,
which is not installed globally:

```bash
find ~/.claude/plugins/synced -path '*your-workspace-brand-docx/scripts/build_brand_docx.js'   # the builder (B below)
npm install --prefix <scratch>/ndocx docx                                            # once per machine
NODE_PATH=<scratch>/ndocx/node_modules node <B> --in tldr-out/<slug>/brief.md \
  --out tldr-out/<slug>/brief.docx --title "<brief title>"
pandoc tldr-out/<slug>/brief.docx -t plain | head -40                                # read it back
```

To fix the layout (rows that split, headings left alone at a page end), copy
the builder into the work folder and patch the copy: `cantSplit: true` and
`tableHeader: ri === 0` on table rows, `keepNext` on headings. Never edit the
plugin's copy.

**Infographic poster.** One `poster.html` at 1200×1600: the spine as the
headline claim, the three findings as three figures drawn with eli5's figure
grammar and label rules, the ask as the footer. Audit the SVG text with eli5's
`scripts/svg_text_audit.py poster.html` to zero findings, then:

```bash
bash scripts/render.sh png tldr-out/<slug>/poster.html tldr-out/<slug>/poster.png 1200x1600
```

Read the PNG before you deliver it, bottom edge included: the screenshot
stops at 1600 px and anything below that line is cut without a warning.

**your-workspace deck.** Load `brand-tools` and use its Marp mode (Mode 4; Mode 6 when the
deck will be viewed in a browser). Five to eight slides. Every slide headline
is a claim sentence from the storyboard, never a topic word; the evidence and
its ledger ids go in the speaker notes. When there is a full document, the
last slide is "Read the full document": its title, its file name and where
the reader finds it (the same words as the brief's last line, starting
`Full document:`). brand-tools owns the brand and its QA.
Marp mode yields HTML, PDF and slide PNGs; brand-tools ships no Marp-to-PPTX
converter. For an editable PowerPoint, write `build_pptx.py` in the work
folder: python-pptx on `~/.claude/skills/brand-tools/assets/template/brand_template.pptx`,
text and speaker notes read from `deck.md`, charts as native shapes in the
your-workspace palette (no pictures of charts). Then build, check and look at it:

```bash
uv run --no-project --with python-pptx python build_pptx.py                    # writes deck.pptx
uv run --no-project --with python-pptx python ~/.claude/skills/brand-tools/scripts/eval_checks.py deck.pptx
soffice --headless --convert-to pdf --outdir qa deck.pptx && pdftoppm -r 40 -png qa/deck.pdf qa/p
pdffonts qa/deck.pdf                                                           # Verdana only
```

Read every slide PNG. Without a built PPTX, say in the delivery message that
there is no editable PowerPoint.

**Video (only when the user asked for one).** Load the `video-creator` skill (it needs that skill; without it, skip the video and say so). Pick its theme by name from the audience
before `lv.py init`, because the theme sets the colours, the font and the logo
in every frame (`lv.py themes` lists the names):

| Audience | Theme |
|---|---|
| A repo or a brand with its own theme pack | `--theme <name>`, the pack's name (the deck skill for that brand names it in its own text) |
| Anyone else, or no brand named | `--theme neutral` |

Default to widescreen 16:9 for a computer (`"format": "landscape"`,
1920x1080) with an English Kokoro voice-over, 90 to 120 s, under 50 MB.
Captions are never burned in: the video carries soft subtitles, and the
player offers them off by default. Never default to the phone format; use
`"portrait"` only when the user asks for a phone video.

Offer the style before `lv.py init` (`--style`): modern (type, icons and
animated charts; the default for a business TL;DR), hybrid (modern plus
clean flat illustrations), or street (one illustrated place). Build nothing
until the user picks. Before render, write video-creator's `claims.json`
from this skill's claim ledger: every said or shown claim gets its source
and passage, and render stops on any unsupported claim.

The video is a story, not a summary of the brief. Before any scene, follow
video-creator's `STORY.md`: one recurring thread (a person, a place or a
question) from the opening to the close; a beat sheet of opening scene,
stakes, the answer (your spine), the catch, the turn, what it takes (the
ask) and the close; a three-sentence retell; and the narration written for
the ear. Show the owner the storyline and build nothing until they approve
it, the same rule as an executive deck. Before render, run its story check
(hook in the first 10 s, one catch and one turn, a payoff that returns to
the opening, the retell still true); after render, its watch-through on
motion strips (vehicles face their way of travel, nothing passes through
another object, nothing half-built, no long still frames) and a /ui-craft
REVIEW of the strips; fix every blocking and major finding before delivery.
The close is a story moment on the thread, never a disclaimer or a line
about who decides.
Scenes are motion storytelling: a visual metaphor kept across scenes,
charts that build on the word that says each number, transitions that
carry the thread, not slides with captions.
When the thread is a person or a vehicle in one place (a station, a
shop, a site), use video-creator's `STREET.md`: one stage behind every
scene, each number on the object it describes, and its continuity check
on the motion strips before delivery.

Spell numbers for the ear in the narration and map each one back to its
ledger form in `caption_replace` (`"fifty million euros": "€50M"`), so the
gate checks the captions too. Shared brand names (Lidl, Fastned) already
sit in video-creator's `design/pronounce-en.json`; put other hard names in
`pronounce` as `"Name": "respelling"` and read the Whisper transcript that `lv.py qa`
writes for each name, euro amount, percentage and unit. End on a card that
names the full document, wrapped in `<!-- tldr:full-doc -->` and
`<!-- /tldr:full-doc -->` so the gate skips its file facts.

Name the theme in the delivery message. Write its `brief.md` from yours:
the one takeaway is the spine, the key facts are ledger rows copied verbatim
with their source, the constraints include "say nothing the ledger does not
hold". Its scenes follow the approved `story.md` beats, not the order of the brief. Run the render in the background
and report elapsed time; it takes minutes. video-creator owns lint, QA and
the visual checklist.

**The matrioska (layered pack): the top-level wrapper, the main deliverable when built.**
One HTML file holds every output, nested by depth like Russian dolls, so a
reader picks how deep to go. Levels, in order, and EACH ONE OPTIONAL: Watch
(the video), Slides (the deck PDF as pictures), then the `levels` in
`pack.json` (the short version first, the full document last). A pack needs at
least two levels; the build stops with fewer. Counts ("Four levels"), the bar,
the "Go one level deeper" buttons, the dolls, the doors and the downloads
renumber themselves from the levels that exist.

Design C (owner pick): light ground, white nested cards with two
shells under each level, deeper levels further in, a frosted bar with a
segmented level control (minutes chip; orange on the active level), the system
font stack. Level 1 opens with the proposal: an "Our proposal" pill, the
title, the governing sentence and three tiles (why it matters / what is
different / what we ask, in the explainer opening's own words). With a video,
the video sits beside the governing sentence. Without one (no `video` key, or
`--no-video`), the proposal takes the full width and the first remaining
output follows it inside level 1: no video column, no voice bar, no player
script. The foot of each level shows tiny dolls and a black "Go one level
deeper" pill. A level lands 14 px under the bar.

Nothing is case-specific in the kit: the title, governing sentence, tiles,
level sources, door maps and minutes come from `pack.json` (keys in the
header of `scripts/build_pack.py`), which you write from the outputs and the
ledger.

```bash
~/.cache/video-creator/venv/bin/python <video-creator>/scripts/lv.py phone tldr-out/<slug>/video   # only with a video
uv run --no-project --with pillow --with pikepdf python scripts/build_pack.py tldr-out/<slug>/pack.json tldr-out/<slug>/pack.html [--no-video]
python3 scripts/pack_lint.py tldr-out/<slug>/pack.html --ledger tldr-out/<slug>/ledger.md
for m in tab blob nojs; do NODE_PATH=<dir with playwright>/node_modules node scripts/pack_test.js tldr-out/<slug>/pack.html $m; done
NOPLAY=1 NODE_PATH=... node scripts/pack_test.js <media-stripped copy of pack.html> srcdoc   # strip data:video and data:audio first: srcdoc has a size limit
```

- **The governing sentence is word for word the same in every layer.** The
  build stops when a document level, the slides PDF or a level PDF does not
  hold it. The video narration is spoken, not checked.
- **Doors.** `"doors": {"short>brief": {"0": 1, "4": "h3:Food"}}` maps unit n
  of a level (the n-th match of its `units` selector; `h2` puts the door at
  the end of that section) to a heading of the next level. For a pair with no
  explicit map, an element with `data-claims` gets a door to the heading named
  by the first claim whose locator (`§3`, `§Name`) resolves in the level whose
  `"source"` is that claim's source id. The build prints every unresolved door.
- **Size.** Video: x264 veryslow, crf 36, tune animation, High at level 4.0,
  1080p, faststart (SSIM about 0.996; `lv.py phone`). All audio AAC 32 kbit/s
  mono 24 kHz. Slides WebP quality 76 from the PDF at 120 dpi. PDFs repacked
  losslessly with pikepdf. No HEVC: bigger on this kind of video and unsafe on
  Windows.
- **Numbers.** `pack_lint.py --ledger` checks every number in the title, the
  short version and the first subtitle track against the ledger; the full
  documents are sources, not claims.
- **The test step.** `pack_test.js` runs in Google Chrome by playwright
  (`npm install playwright` into a scratch folder, no browser download). Four
  modes: `tab` (a browser tab, phone and desktop), `blob` and `srcdoc` (a
  sandboxed frame, as in the Claude app preview), `nojs` (scripts off, as in
  the iPhone preview). Every mode must print ALL PASS. Without a video it
  prints "skip player checks" and passes. `SHOTS=<dir>` keeps the screenshots.

iPhone file preview rules. Each was found on the owner's iPhone (2026-12-08/09);
`pack_lint.py` checks every one:

| Rule | Why |
|---|---|
| ONE HTML file, nothing sent beside it; no text that points to another file. | The reader gets one file by AirDrop or mail. |
| Everything essential works with scripts off. | The preview runs no script and shows no `<noscript>`. |
| Video: one native `<video controls playsinline preload="none">` with ONE data-URI H.264 High@4.0 + AAC MP4 (`lv.py phone`). | It plays in the preview. A link to a data-URI video, a download link and an `<object>` do not; an `<iframe>` whose src is the data-URI video also plays. |
| Never a `<track>` in the markup. Cues sit in a `<template>`; script adds them and swaps the PT/ES voice. | A `<track>` stops playback in the preview. |
| No `viewport-fit=cover`. | It slides the page under the preview bar. |
| Navigation in script, no address change; in-page links work in app preview frames. | Plain `#links` do nothing in a sandboxed frame. |
| Slides full screen is a CSS checkbox; with scripts off it keeps a 64 px top margin and puts Close at the bottom. | The preview bar covers the top of the screen. |
| Never tell the reader to "open in Safari" as the route. | An iPhone cannot hand a received HTML file to Safari. Design for the preview itself. |

When the pack is built, it leads the delivery message; the other files follow.

## 7. Consistency gate, review, deliver

Run the gate over every rendered output. Name only the outputs you built: the
gate reports a file that does not exist as `MISSING`.

```bash
python3 scripts/ledger_check.py tldr-out/<slug>/ledger.md \
  --ask "<the confirmed ask>" \
  tldr-out/<slug>/brief.md tldr-out/<slug>/page.html tldr-out/<slug>/poster.html \
  tldr-out/<slug>/deck.md tldr-out/<slug>/video/script.json \
  tldr-out/<slug>/video/scenes.html
```

It lists every number in an output that the ledger does not hold, and every
output where the ask does not appear verbatim. Fix the output or the ledger —
never silence the finding. A number you computed yourself (a recomputation,
a difference, a year counted from a contract term) goes into the ledger as an
`estimate` row with the arithmetic in the words column before it appears
anywhere; an axis tick is a number too, so tick axes at ledger values. Never
delete a true figure or a tick to make the gate pass — one eval run dropped a
"4%" tick that way and the page lost its scale. Exit 0 means zero findings.
The gate matches a number by value only: "16×" passes when any "16" is in the
ledger, so read a changed multiplier or ratio yourself. Spelled-out numbers in
video narration are not checked; the `visual` and caption fields are.

When the outputs travel, run eli5's two-pass adversarial review on the page
and record the verdict in `review.md`. The brief and the deck inherit the
page's verdict only when they changed no number and no wording of the ask;
otherwise say they are unreviewed. When no page was built, the brief is the
reviewed object instead: pass 1 gets `brief.pdf` alone, pass 2 gets it with
the ledger and the sources, same severity scale, same record. A board brief
that nobody but its author has read is the thing this skill exists to
prevent.

**Deliver in one message.** The brief's bottom line as the first sentence.
Then the links or paths, one line each, the layered pack first when built. Then the sources block. Then what you
could not verify — a render you did not open, a review you skipped, a dub you
did not listen to. Report the three word counts eli5 asks for when a page was
built. End with the state line.

## Rendering checks

Read [rendering notes](references/rendering-notes.md) before rendering the selected outputs.
Apply the checks for each selected format.

## Why these rules

Sourced in `references/why-these-rules.md`: the one-page decision-first brief
shape, extraction before writing, hallucination rising with document count,
attribute-first generation, the three-spines habit and the word budget that
fails the build. Read it before loosening a rule.
