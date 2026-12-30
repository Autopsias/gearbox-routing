# Street stage kit: one world, numbers in it, continuity checked

Use this when a video follows one person or one vehicle through one place (a
station, a shop, a street, a site). Every scene plays on the same large stage;
the chart band above it carries the numbers; the world itself carries the rest.
Proven on a 12-scene, 3-minute explainer, where a reviewer found
"slides with a car pasted in" until the street became the stage.

## 1. The stage: draw it once

- One backdrop `<div class="world-bg">` (an inline 1920x1080 SVG) sits in the
  body BEFORE the scenes and behind every one of them. Scenes are transparent,
  so the street never pops or shifts at a cut.
- Turn off the runtime's scene drift for this kind of video:
  `.ds-stage{transform:none!important}`. The drift scales each scene by 1.8 %,
  which moves a parked car off its charger against a fixed backdrop.
- The stage holds the fixed set only: sky, skyline, road, the main building,
  the canopy, the shop. Draw every object as a real object. A thin stroke with
  no meaning (a "glint", a guide line) reads as a glitch in every scene.
- The time of day is a tint layer per scene (`tint('dawn')`, `'day'`,
  `'cool'`), faded, never a new backdrop.
- Keep the upper band (y 120 to 460) for the headline and ONE compact chart.
  The street keeps y 460 to 1000.

## 2. Movers: one car, one person

- A mover is `<div class="mv" data-path="T X Y; T X Y; …" data-face="right">`.
  Times are cues (`+0`, `@c+0.6`, `end-1.6`); the runtime turns the mover to
  face its way of travel. Check in a frame that the bonnet leads.
- Keep ONE car and ONE driver across every scene. A parked car is a path with
  one point (`+0 550 645`). The person walks between points; a prop they carry
  (a cup) fades in on its own cue after they leave the door.
- A second vehicle of the same kind breaks the story ("whose car is that?").
  Street life that is not a car (a cyclist, a walker) is fine.
- Declare every solid object once in a `data-solid` group (charger, board,
  shop, a building added in one scene). `lv.py lint` fails a mover or a text
  box that passes through one.

## 3. Numbers in the world, not on slides

Put each number on the object it describes, and build it on the word that
says it (`data-in="@cue"`):

| Object | What it carries | How |
|---|---|---|
| Charger screen | a price, a state | `screen('<b>€4</b><span>per visit</span>', …)` |
| Price or menu board | the scene's one big figure | `board(...)`: the menu by default, swapped for the number on its cue (`data-out` on the menu, `pop` on the number) |
| Shop window tag | what a visit buys | `wt(x, y, …, 'wtag')` with a dashed leader |
| Sign post | the two options of a choice | two `sign l` / `sign r` boards on one post |

Rules from the reviews:
- A board in the world is never blank. If it has no number in a scene, it
  shows its real content (a menu), so it never reads as an empty screen.
- Say a number once: on the object OR in the band chart, not both.
- A leader line stops at the edge of the first object it meets. It never
  crosses a sign, a logo or a window frame.
- A bubble or tag keeps 8 px clear of every object, the charger screen
  included. Park it in an empty part of the stage and hold it still.
- Text on a board: 24 px minimum, wrapped inside the board (`white-space:normal`
  and a fixed width), checked in a frame at the longest content.

## 4. Continuity check (before render, then on the motion strips)

Write the continuity list in `story.md` and check each line on the motion
strips (`ffmpeg -vf "fps=6,scale=480:-1,tile=6xN"` per scene):

- [ ] the same car and driver in every scene where they appear;
- [ ] every vehicle faces its way of travel; it enters and leaves from off frame;
- [ ] the person leaves the car through the door, enters the shop through its
      door, and comes back with the prop;
- [ ] a vehicle that must be gone has left the frame before the next one enters;
- [ ] nothing passes through anything (lint `data-solid` plus the strips);
- [ ] nothing appears half-built: every object has an entrance;
- [ ] the last card shows only what the story's end needs (for example, not the
      car that drove away).

## 5. Keep the picture alive

A quiet stretch of narration gives a still picture. `lv.py qa` warns
`video/frozen` when nothing changes for 4 s, or when the picture changes in
under 65% of the half seconds (the slow scene drift does not count). Add a
passer-by on a cue inside each long stretch: a cargo bike about 230 x 110 px
with a filled box, crossing the whole road in about 4.4 s, `data-depth` above
the road. That ends one still stretch. A low share needs a picture that acts
out the voice in every scene.

After any change to the backdrop (`world-bg`), render with `lv.py render
--full`. The render cache keeps scenes captured with the old backdrop, and the
stale check then fails.
