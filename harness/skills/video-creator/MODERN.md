# Modern and hybrid kit: type, icons and animated charts

Use **modern** for business explainers: a decision, a business case, a strategy.
Use **hybrid** when a viewer needs one picture of the real thing (a car, a
charger, a site) beside the data. Use **street** (STREET.md) when the video
follows one person or vehicle through one place. Offer the three; modern is the
default for business videos.

`lv.py init DIR --style modern|hybrid|street` sets `script.json` `style` and the
body class of `scenes.html` (`lv-modern`, `lv-modern lv-hybrid`, none).

## 1. The modern frame

- The canvas is the theme `--bg` with a soft accent glow top right. Nothing else
  moves behind the scene.
- Each scene: `ds-kicker`, then ONE headline (`ds-h1`, one accent word or phrase in
  `ds-accent`), then ONE white plate (`ds-plate`) that holds the chart.
- One chart per scene, at most 3 numbers (lint fails on 4). A number is said once
  in the whole video (lint fails on the second time).
- Icons sit in 84 px tiles (`ds-icon`, `is-accent` for the one that matters). One
  icon set, one stroke weight.
- Every chart has a `ds-meta` caption that names what it measures and whether the
  number is an estimate.
- The runtime moves each scene's children into a `.ds-stage` box (a flex column
  that starts at the scene padding, 790 px tall). To place a plate at page
  coordinates, give it a class such as `abs` with
  `body.lv-modern .ds-scene>.ds-stage>.abs{position:absolute}` and subtract the
  padding (x 140, y 120). A plain `.ds-scene>.abs` selector misses: the box falls
  back into the flow. Keep the lowest box above page y 910 (lint `overflow-y`).
- A number of the form `13.5%` in a tabular font shows a wide gap at the point.
  Set `font-variant-numeric:proportional-nums` on the final number.

## 2. Charts

| Chart | Markup | Animation |
|---|---|---|
| Two or three amounts | `ds-hbars` > `ds-hbar` > `ds-icon`, `ds-label`, `ds-track` > `ds-fill` (inline `width`), `ds-num` | `ds-fill` anim `wipe` on the word that says the amount; `ds-num` anim `count` |
| One value against a range | `ds-scale` > `ds-axis`, `ds-band` (left/width in %), `ds-dot` (left in %), labels | axis `wipe`, band `fade` on its word, dot `data-path` along the axis, `data-face="right"` |
| A trend through time | `ds-linechart` > `svg` with `ds-area`, `ds-line`, `ds-pt`, then `ds-pt-label` per point | `ds-line` anim `draw`, `ds-area` `fade`, each point `pop` on the year the voice says |

Say in the caption when the shape between points is drawn for reading and not
measured.

Animate a `ds-pt-label` with `fade` only: `up` and `left` end on their own
`transform` and drop the label's centring above its point. Place a label where
the line does not pass (for a rising line: left of and above the last point),
and put a short note such as "first service" in the year text, not in a label
on the line.

**Plot every value to scale.** Each chart declares its axis with
`data-scale="min max"`, and each mark declares its value with `data-v`
(`ds-fill`, `ds-dot`, each `ds-pt`; a `ds-band` takes `data-v="from to"`). A line
chart also declares `data-y="y-of-min y-of-max"` in svg units, so a point at value
`v` sits at `cy = y_min - (v - min) / (max - min) * (y_min - y_max)`. `lv.py lint`
measures where each mark is drawn and fails `off-scale` when it sits more than 2%
of the axis from its value, and `chart-scale` when a declaration is missing.
Recompute the curve through the moved points: a point to scale on a curve that
still bends to the old height looks wrong.

## 3. Hybrid illustrations

- At most one illustration per scene, beside the plate, never on it. It supports
  the number; the number stays the largest thing on screen.
- Flat vector inline SVG in a `svg.ds-ill`. One line weight: 4 px. Classes:
  `obj` (a real object: car, charger), `struct` (canopy, column: lighter line so it
  recedes), `ground`, `hot` (the one accent detail).
- Theme colours only. No textures, no faces, no cartoon proportions: a charger is
  about 1.3 times the height of a car.
- A car faces its way of travel. Make the front unmistakable: long bonnet,
  steep rear, a lit headlight at the front.
- Align the illustration to the chart: its ground line on the chart baseline or
  axis.
- Illustrations draw in (`draw` on the lines, then `fade` on the fills) or slide in
  (`left`, about 40 px). No bounce, no overshoot.

## 4. Timing

- Reveal the illustration first, then the chart, then each number on its word.
- Once fully built, the scene holds 3 s plus 1 s per number. Lint fails a shorter
  hold.
- Narration runs at 130 to 145 words per minute over the whole video.
