# Story first: the beat sheet, the approval and the story check

A video is a story told to the ear, not a summary read aloud. Do these three
steps for every video, before `lv.py init` builds any scene, and the fourth after
render. *Why:* 2026-12-08, the owner rejected a phone video that walked through
the document section by section: "no coherent story, it only summarises".

## How much story (every video has some)

Choose the level from the content and the viewer, and write it in `film.json` as `"story"`. Write the case in `"thread"`, one sentence.

| Level | For | What carries it | Strong scenes |
|---|---|---|---|
| `clear` | an update, a procedure, a memo, up to about 90 seconds | one real example opens and closes the video | at most a third |
| `case` | a lesson, a strategy, a decision to take | one real case runs through every scene: what somebody wants, what stops it, the turn, the result | at most half |
| `film` | a launch, a welcome page, a vision | the same, with a surprise and the best objects | no limit |

**Each own scene is strong or quiet** (`"weight"`):

- **Strong:** the real place or object, depth, a moving camera. For the opening, the problem, the turn, the one idea to remember and the end. It costs a design.
- **Quiet:** one real page, close, with much empty space. For what the viewer must read, compare or count. The program makes it from `film.json` ([FILM.md](FILM.md), "Real pages"). Only a page that is not in that table is a quiet `own` scene.
- Both have the same light, print and materials. Change from wide to close, from movement to a hold. Never more than 3 quiet scenes in a row.

**Techniques.** Use the ones that carry the content:

1. Open inside a concrete moment, in the first 5 seconds: a name, a time, the real words. No greeting, no title card.
2. The same object comes back in the scenes: the same message, the same order, the same amount. The viewer always sees what the idea does to it.
3. Ask one question early and answer it at the turn.
4. First the example, then the rule and its technical name.
5. Show the same thing twice, before and after, with the same data.
6. End on the opening moment, now changed.

**A detail that is only interesting stays out.** Test: does the scene say less without it? *Why:* in 50 studies, decoration made people learn a little less (g = -0.16, Cheng 2026). In a test with a 15-minute lesson, good design helped at the end only when a story held it together; without a story it did harm (Endres 2024, 128 people). A story alone gives a small gain (g = 0.16, 30 studies, Tobler 2024, not yet reviewed by others).

## 1. Beat sheet (before any scene)

Write `story.md` in the project folder. Pick ONE recurring thread first: a
person, a place or a question that opens the video and comes back at the close
(for example one baker on one morning, followed from start to end). Then
write one line per beat, in this order:

| Beat | What it does |
|---|---|
| Opening scene | A concrete moment with the thread: a person or a situation, never a statistic or a title |
| Stakes | What is lost or won for that person, and for the business, if nothing changes |
| The answer | The one takeaway (in /tldr, the chosen spine) |
| The catch | The real obstacle or cost; the reason the answer is not obvious |
| The turn | The fact or move that gets past the catch |
| What it takes | The ask: what must be done, by when, at what cost |
| Close | Back to the opening thread, now changed, shown in action; the last line pays off the first |

Under the table, write the three-sentence retell: three plain sentences that a
viewer who never read the document could say after one watch. If you cannot
write it, the story is not ready.

Then write the narration for the ear: short spoken sentences, one idea each,
numbers spelled as they are said, no list read aloud, no "section 2 shows".
Each scene serves one beat; a beat may take two scenes.

## 2. Storyline approval (a gate)

Show the owner the thread, the beat table, the three-sentence retell and the
narration before you build any scene. Build nothing until they approve it, the
same rule as an executive deck. Unattended (no one to ask): stop after
`story.md` and deliver it as the result, not a video.

## 3. Story check (before `lv.py render`)

Read `script.json` against `story.md` and record PASS or FAIL for each line in
`story.md` under `## Story check`:

- Hook: the opening scene and its first line land in the first 10 seconds.
- Tension: exactly one catch and one turn, both spoken, in that order.
- Payoff: the last scene returns to the opening thread.
- Close: the close is a story moment on the thread (the person acts, the place changes), never a disclaimer or a governance line ("these are positions, not decisions", who owns the decision). Those lines belong in the document, not in the video.
- Retell: the three-sentence retell is still true of the script as written.
- Not a summary: no two neighbouring scenes simply list facts from neighbouring
  sections of the source.

Any FAIL: fix the script, then check again. Do not render on a FAIL.

## 4. Motion storytelling (scene rules)

Scenes move with the voice; they are not slides with captions.

- Show the real thing that the sentence is about, not a metaphor for it, and keep
  one real object across scenes so the thread is visible (owner).
- Build charts as the voice speaks: each bar, line or number appears on the cue
  of the word that says it (`[[cue]]` marks in the narration).
- Carry the thread through transitions: the object or person of one scene moves
  into the next, instead of a cut to a new title.
- At most one short on-screen line per scene besides the captions.
- A vehicle faces its way of travel and stays out of other objects: move it with `data-path` and `data-face`, and mark chargers, shops and kerbs `data-solid` (design/DESIGN.md, Motion). One thread object appears once per scene: never a second copy of the same car or person.
- A chart appears whole: a label comes in with its bar or number, never before it.
- Once a chart is fully built, hold it 3 s plus 1 s per number before anything changes. At most 3 numbers per scene, and say each number once in the whole video.
- No long still frames: something on the thread moves or appears at least every 6 seconds, and the close ends on movement or the final line, not on an empty road.

## 5. Watch-through review (after render)

After `lv.py qa` passes, review the full MP4 from start to end as a viewer
would. Stills every 2 seconds miss motion faults (a car that drives backwards
looks parked in a still), so read motion strips:

1. Per scene, a strip at 2 fps: `ffmpeg -ss <start> -to <end> -i video.mp4 -vf "fps=2,scale=480:-1,tile=6x<rows>:padding=4:color=white" wt/scene-<id>.png`.
2. For every scene where something moves, a strip at 8 fps over the movement (`fps=8`), so each step of the move shows.
3. Read every strip in order with the Whisper transcript that `lv.py qa` wrote beside it.

Write under `## Watch-through` in `story.md`, one PASS or FAIL line each:

- Direction: every vehicle's front points the way it moves.
- Solids: no object passes through or into another (car into charger, car into shop, a backdrop drawn over a car).
- Edges: a moving car or person enters and leaves at the frame edge, never at the edge of a box inside the frame.
- Whole: nothing shows half-built (a label with no bar, an empty card, a title with no content for more than about 1 s).
- Still frames: no stretch of 6 s or more where nothing moves or appears, and no empty band held across a scene.
- Thread: one copy of each thread object per scene.
- Attention: where it drops, where the voice and the picture disagree, and whether the three-sentence retell holds.

Then run a /ui-craft REVIEW on the strips and the key frames (graphics, drawings, animation and timing, type, colour, layout, transitions), with the blind `ui-craft-reviewer`. Put `REVIEW-RULES.md` word for word in its brief. Record its findings as blocking, major or minor under `## ui-craft`. Fix every FAIL and every blocking and major finding, then render again before delivery.
