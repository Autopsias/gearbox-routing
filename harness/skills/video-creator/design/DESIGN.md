# Dojo: the lesson-video design system

One set of components for every video, in the look of the project's theme. Scenes are built only from the components below; never write
one-off CSS for a scene beyond a height or font-size tweak on a single element.

## Canvas and safe areas
- 1920x1080, 30 fps. Content padding 140px sides, 120px top. Bottom 170px is the caption zone: no content there.
- Phone format: `"format": "portrait"` in script.json gives 1080x1920. A portrait block in `components.css` stacks splits, cards and stats in one column, raises the type sizes and uses 96px side padding (the runtime safe margin is 80px). Write one-column scenes; check the stills at phone size.
- Content is vertically centred by default; add `is-top` to a scene to pin it to the top.
- Brand mark top right (the theme pack decides: name plus a strip, a logo, or nothing), progress bar along the bottom: added by the runtime.

## Themes
`_ds/theme.css` = the components, then the project's theme, then the pack's extra CSS, so a theme can restyle any component. `script.json` records the theme by name; `lv.py init DIR --theme NAME|PATH.css` sets or switches it.
- A theme pack is `<name>.css` (the `:root` tokens; its first comment may say `(lv-brand: Name)`), an optional `<name>.json` with settings, and asset files `<name>-*` beside it (a logo, fonts). The settings are in HAND.md, section "Theme packs".
- `neutral` (in this folder, `themes/neutral.css`): white canvas, grey ink, one blue accent, Inter, no brand mark. It is the default only for a new project.
- Any other theme is found by name in the repo that owns it (`.claude/video-themes/`), in a sibling skill's `assets/video-theme/`, or in the folders of `LV_THEMES`; or given as a path.
- A motif strip (a row of coloured blocks) belongs to the pack: its extra CSS declares `--lv-strip` (selector), `--lv-strip-tokens` (colour variables, in order) and `--lv-mark-strip` (classes of the strip inside the brand mark), and the runtime fills the strips.
Write scenes for the components, never for one theme.

## Tokens (a theme sets these `:root` names)
- Paper `--bg`, `--surface`, ink `--ink`, secondary ink `--ink-2`, muted `--muted`, line `--line`.
- One accent `--accent` (one idea per scene gets it) with `--accent-soft`; `--good`, `--info` and their soft tints; dark scene colours `--dark-bg`, `--dark-ink`, `--dark-ink-2`.
- Type: Inter (`setup.sh` downloads it, so every machine renders the same), JetBrains Mono for prompts.
  Display 136, H1 100, H2 70, lead 46, body 34, meta 26 caps, captions 38. Nothing under 24px.

## Components
| Class | Use |
|---|---|
| `ds-kicker` | Small caps label above every headline: section or source |
| `ds-display` / `ds-h1` / `ds-h2` | Headlines (title scenes / statements / content scenes) |
| `ds-lead` | One supporting sentence under a headline |
| `ds-statement` + `ds-line` | Two or three huge words, one per line (contrast moments) |
| `ds-accent` `ds-good` `ds-dim` | Colour one word |
| `ds-strike` (anim `strike`) | Cross a word out on cue |
| `ds-mark` (anim `mark`) | Highlighter sweep on cue |
| `ds-tags` > `ds-tag` | Short pills that pop in as each is said |
| `ds-vs` > `ds-panel` + `ds-arrow` + `ds-panel.is-good` | Before / after, A vs B |
| `ds-bars` > `ds-barcol` > `ds-num` (count) + `ds-bar` (grow, inline height) + `ds-label` + `ds-sub` | Comparing 2 or 3 numbers |
| `ds-stat` | One huge number with a line of context |
| `ds-cards` (`--cols`, `is-dense` for 5 columns) > `ds-card` > `ds-idx`, `ds-card-title`, `ds-card-meta`, `ds-card-body` | Catalogues: roles, tools, options. Max 10 |
| `ds-steps[data-focus]` > `ds-step` > `ds-idx`, `ds-step-title` | Numbered habits or steps; earlier ones dim |
| `ds-who` + `ds-prompt` > span (anim `type`) | A prompt the viewer can copy, typed out as it is read |
| `ds-quote` + `ds-cite` | A short quotation |
| `ds-figure` > `ds-frame` > `ds-zoom[data-kb="1 1.03"]` > `img` + `ds-focus` boxes, then `figcaption.ds-credit` | An image or diagram from the source. The frame takes the image's shape; `--fig-h` sets its height (480 to 600 px under a headline). `ds-focus` (anim `focus`, `left/top/width/height` in % of the image) rings the part being narrated and dims the rest; give each a `data-out` before the next. Always credit the source |
| `ds-split` with text left and a `ds-figure` right | Tall or square images |
| `"chapter": "Title"` on a scene in script.json | Long videos: adds a tick on the progress bar; put "Chapter N · Title" in that scene's kicker |
| `is-dark` on a scene | The one "big idea" scene per video |
| `body.lv-modern`: `ds-plate`, `ds-icon` (`is-accent`), `ds-meta` | Modern style (MODERN.md): one white plate per scene, icon tiles, a chart caption |
| `ds-hbars` > `ds-hbar` > `ds-icon`, `ds-label`, `ds-track` > `ds-fill` (anim `wipe`), `ds-num` (count) | Two or three amounts as horizontal bars |
| `ds-scale` > `ds-axis`, `ds-band`, `ds-dot` (`data-path`) | One value against a range |
| `ds-linechart` > svg `ds-area`, `ds-line` (anim `draw`), `ds-pt`, then `ds-pt-label` | A trend through time |
| `data-scale="min max"` on each chart, `data-v` on each mark (`data-y` on a line chart) | Every value plotted to scale; lint fails `off-scale` past 2% of the axis |
| `body.lv-hybrid`: `svg.ds-ill` with `obj`, `struct`, `ground`, `hot` | Hybrid style: one flat illustration beside the plate, 4 px lines |

## Motion
- Every element appears with `data-anim` and `data-in`. Times come from narration cues: `@cue`, `@cue+0.3`, `+1.2` (from scene start), `end-1`.
- Animations: `up` (default), `fade`, `pop`, `left`, `wipe`, `grow`, `count`, `strike`, `mark`, `type`, `draw`.
- One easing family (cubic out / in-out), 0.5 to 0.8 s. Scenes fade through paper in 0.3 to 0.4 s and drift 1.8% so no frame is ever dead.
- A thing appears when the voice says it, never before. Everything is on screen at least 0.8 s before the scene ends.
- At most three things move at once.
- A drawing that travels (a car, a person) moves with `data-path="time x [y]; time x [y]"` (times as in `data-in`, x and y in px from where it is laid out) and `data-face="right|left"`: the side its front points to as drawn. The runtime turns it to face its way of travel and keeps that heading when it stops, so a car never drives backwards. Never move a drawing with your own script: `lv.py lint` can check only `data-path` movers.
- Mark the fixed objects a mover must not drive through with `data-solid="name"` (a charger, a shop). Give movers and solids a layer with `data-depth` (default 0): a mover on a nearer layer (`data-depth="1"`, the near lane) passes in front; on the same layer an overlap is a FAIL.
- `lv.py lint` runs the motion check over each scene at 10 frames per second: `mover-no-face`, `passes-through`, `clipped-mover` (a box with `overflow` other than visible cuts a moving drawing off inside the frame: let it run to the frame edge), `half-built` (a bar's label on screen 1 s or more before its bar or number: give the label the bar's `data-in`) are FAIL; `static-tail` (nothing new for the last 6 s or more of a scene) is a WARN.

## Adding a theme (or swapping in a /design system)
Copy `design/themes/neutral.css` (or the pack of the nearest repo), map the colours, fonts and radius onto its `:root` tokens and @font-face rules, and
keep the font family names `LV Sans` / `LV Mono` (lint checks `LV Sans` loaded). Brand-mark rules go in the same file; brand-only components go in the pack's `extra_css`. Never edit
`components.css` for one brand. Re-run `lv.py lint` and look at the stills: contrast and wrapping change with a new font.
