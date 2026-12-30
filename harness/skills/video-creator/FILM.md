# film.json: one small file makes the whole video

You write `film.json`. The program does the rest: voice, scenes, timing, checks, draft, final video. Do not write HTML, do not open the engine's code.

    LV make DIR --draft                          draft/index.html for the owner (2 to 6 minutes)
    LV make DIR --draft --seen                   the next draft, after the owner saw one: the page names the scenes that changed and shows the old picture
    LV make DIR --approve "the operator: approved"    the final video, checks and player. Only with the owner's real words

If a run stops, it prints `FIX <scene> <fault>` lines. Correct all of them in `film.json` in one edit, then run the same command again.

## The story (before you write scenes)

1. One takeaway in one sentence. One thread (a person, a place or a question) that opens the video and returns at the end.
2. Opening with a concrete moment, then what is at stake, the answer, the one catch, what gets past it, what to do, the close.
3. **Each spoken idea has its own picture.** If the voice says "general questions, refunds and technical problems", three things appear, one on each word. A sentence with no picture is a fault.
4. Write for the ear: short sentences, one idea each, about 2.2 words per second. 8 to 40 words per scene; 60 s is about 7 scenes and 135 words.
5. Every number and every fact comes from the source. Copy the passage that proves it into `facts`. Leave out what you cannot prove, and check the sense of it: would the owner call it wrong?

## The file

    {"title": "...", "theme": "acme", "source": "Memo of 12 December", "names": {"Nguyen": "Win"},
     "say_as": {"forty percent": "40%"},
     "scenes": [
       {"id": "flow", "show": "flow", "head": "Sort first, then *send*", "from": "A message", "hub": "Router",
        "items": [["Questions", "A short answer"], ["Refunds", "Check, then pay"]],
        "say": "A router names the kind. [1] Questions go one way, [2] and refunds go another way.",
        "facts": [["what the video says or shows", "the words in the source", "the arithmetic, only if you calculated it"]]}]}

- `[1]`, `[2]` in `say` stand before the word that names item 1, item 2. Every item needs its mark. `[pause 0.6]` adds silence.
- `*words*` in a text take the accent colour: one per headline. `head` has at most 8 words.
- Numbers: write them as words in `say` and map them in `say_as`, so the subtitle shows "40%". Say each number once in the whole video, at most 3 per scene. Every number said or shown stands in a `facts` line of that scene.
- Write the exact value of the source on the object: "5 working days", "The same week", "One-page request". Never a vague word such as "within days": in the test, viewers lost exactly these facts.
- Every scene is drawn as real objects in a room. So write titles of 1 to 3 words on items, and `sub` of at most 5 words.
- `theme`: a pack name (`LV themes` lists them), or leave it out for neutral. `names`: how the voice must say a name. `"dark": true` for the one big idea. `"chapter": "..."` starts a chapter.

- Other languages, only when asked: `"dubs": {"es": {"say": {"flow": "..."}, "say_as": {}, "names": {}}}` with one text for each scene id, without marks, about as long as the English one. Codes: `es`, `pt-PT` (European Portuguese). Add them after the draft is approved: they do not change the picture. `make` speaks them while it draws and goes on by itself when the online pt-PT service stops it (about 20 scenes, then 429). A lesson gets no copy for the phone preview: `LV phone DIR` makes one.

## A full lesson (10 to 20 minutes)

The same file and the same command as a short video. Read the lesson rules here; the rest of this guide holds too.

- Cover every section of the source, in its order: what it says, why, one example, what it means for the viewer. Cut nothing; never pad a short source.
- Put `"chapter": "Title"` on the first scene of each chapter, also on the first scene of the lesson. A chapter has 7 to 12 scenes (2 to 4 minutes). Each chapter gets another room by itself.
- First scene: strong, the concrete moment of the case. Last scene: strong, the same place, with two or three questions that the viewer answers aloud.
- About one scene in three is strong (`own`); the others are real pages. A designer costs money for each strong scene ([What it costs](#what-it-costs)), a page nothing.
- **Teach, do not only tell** (owner, 2026-12-29; only for lessons, never for a summary or a `tldr` video):
  1. *A question first.* Within the first two scenes the viewer must decide something in the case ("Does she do it?"). The last chapter answers it.
  2. *New words before the rule.* When a chapter needs two or more technical words, its second scene explains them, each in one line with a known example. No scene uses such a word before that.
  3. *One idea for each scene.* A dense chapter (law, numbers) first names its parts in one sentence, says "first", "second" at each part, and gets `[pause 0.4]` between ideas. Definitions stand in the sentence that uses the word.
  4. *A stop with one question at the end of each chapter.* Put `"check": {"ask": "...", "options": ["...", "..."], "right": 2, "why": "..."}` beside `"chapter"` on the chapter's first scene. The player stops at the end of that chapter, asks, shows the right option and the reason, and goes on. Ask what the viewer would do in a new small case, not which word the voice said. 2 to 4 short options, each a mistake that real people make; the right one not always at the same place; only what this chapter taught. In other languages: `"dubs": {"es": {"ask", "options", "why"}}` inside `check`.
  5. *A label must be true alone.* The large word on a page may not say the opposite of the small line under it ("Guaranteed level / no longer required" read as a duty).
  *Why:* questions in a video help when the video stops for them (g = 0.52, 17 studies, Ploetzner 2022; one class of 86 students showed nothing, Deng 2024), a question before the content helps for what it asks (g = 0.54, St. Hilaire 2023), short parts help (d = 0.32 to 0.36, Rey 2019), words first help (d = 0.46, Mayer 2017). The 6-minute limit that many guides repeat comes from free online courses (Guo 2014); a course with enrolled students gave 12 to 20 minutes (Lagerstrom 2015), so a lesson keeps its length and gets stops. This is a trial on one lesson: the questions go into other lessons only when quiz scores or finished videos get better.
- Look at pictures from the moving draft, ten for each strong scene: blank cards, a title on an object and half sentences are not visible in `set.jpg`.
- Write one chapter for each Write or Edit call. Then run the command once for the whole lesson.
- The flat look (`"look": "flat"`) is fast, but it looks like flashcards, which the owner rejected. Use it only when he asks for it.

## The picture of a scene: the film's own place first

The objects of a film are made for its content. So every strong scene is `"show": "own"`; the quiet ones are real pages (below) with the film's own words:

    {"id": "sort", "show": "own", "weight": "strong", "head": "First, *sort* the message", "items": [["Questions"], ["Refunds"]],
     "words": ["My parcel arrived broken."],
     "does": "The customer's message lies open. The label Refunds lands on it, and its page of instructions opens.", "say": "[1] Questions go one way, [2] refunds another."}

- Before you write scenes, choose **one place** that belongs to the subject, where all scenes can happen: the desk where the messages are read, a parking place with a charger, the worktop of a bakery, a courtroom. Say it in the field `"place"` of the film, in one sentence, with what lies under the things and what stands behind them ("a steel worktop in front of white tiles, at five in the morning"). A desk is right only when the subject happens at a desk.
- `does` says in one line what happens in that place while the voice speaks: the real action, not a decoration and never a metaphor (no machine that stands for a program), and only what a person there can see: no air, heat or data that flows. Of a big thing (a house, a street, a factory) name the part where it happens. The designer of the set builds from it ([SET.md](SET.md)).
- `items`: 1 to 4 titles of 1 to 3 words that stand as print on objects, one for each mark.
- **Story:** first read "How much story" in [STORY.md](STORY.md) and nothing else there. Then write `"story"` and `"thread"` for the film and `"weight"` for each own scene. Let the case speak in `say`: its person, its words, what changes for it. An invented case is an example, so the voice says so once ("Picture Anna"). Every rule and every number still comes from the source.

### Real pages: the quiet scenes

What the viewer must read stands on the page where they meet it in real life. The program makes these pages from `film.json` alone, in the place that the designer chose for the film (`PLACE` in `set.py`) and with another view each time, so they cost no designer (2026-12-29: the pages that three models had to build looked the same or worse).

| What the viewer reads | show | Fields; in a text " \| " starts the next line or column |
|---|---|---|
| the settings of a program | `settings` | `page` (title of the page), 2 to 5 `items` [name, value] |
| two or three versions, accounts, plans side by side | `choice` | 2 or 3 `items` [name, up to 2 lines]; `page`, for example `"Account"`: they are two screens, for a program or an account; without it they are printed cards, which reviewers called flashcards; `things`: the real thing in front of each card, for example `["phone 16:40", "badge Marta"]` (`phone` with a time, `badge` with a name, or `""`) |
| a list with values | `table` | 2 to 5 `items` [name, up to 3 values], for example ["Tomorrow", "rain", "40 loaves"] |
| terms, a contract, small print | `terms` | `page`, 2 to 4 `items` [name, what it says, up to 2 lines] |
| a short list on a phone | `phone` | `page`, 2 or 3 `items` [name, one line] |
| one setting that is turned on or off | `switch` | `page`, `setting` (its name, up to 2 lines), 2 to 4 `items`: ["On", what follows], ["Off", what follows], then other rows |
| a prompt and its answer, a message | `chat` | 2 to 4 `items` [who, up to 3 lines]; who speaks first stands at the right |
| when it happens | `dates` | 1 to 3 `items` ["2026-12-18" or "2027-04", a label] |

    {"id": "train", "show": "settings", "head": "Personal ChatGPT: the *settings*", "page": "ChatGPT personal",
     "items": [["Training", "on until you turn it off"], ["History", "kept until you delete it"]], "say": "Your chats [1] can train the model. They [2] stay until you delete them."}

`"dark": true` puts a page or an own scene on a dark desk with a white title: a strong change of light. Use it for one scene in five at most, never for two in a row, and for the screen or the paper that must stand out.

Write the real words of that page, not a summary. `switch`, `chat` and `dates` are events: something happens on them. After three other quiet scenes in a row comes an event or a strong scene. Never invent a page of a real product: show a setting only when the source says that it exists.

**Ready kinds** (table below) are the exception: for one amount (`number`), a share (`share`), amounts to compare (`bars`), a picture from the source (`figure`) or exact words (`quote`). Use the others only when the owner wants a quick or very cheap video: those pictures look the same in every film.

## The ready kinds (`show`)

| The idea | show | Fields |
|---|---|---|
| a person asks, an app answers, code | `screen` | `head`, 1 to 4 `items` [who, text]; who = "code" shows code |
| work goes through stations, each adds something | `line` | `head`, 2 to 4 `items` [title, sub] |
| a check: right goes on, wrong leaves | `gate` | `head`, 2 `items` [title, sub], the right one first |
| two things against each other, a trade-off | `balance` | `head`, 2 `items` [title, sub, true for the one that wins]; none = level |
| one hands out work and collects it | `team` | `head`, 3 `items` [title, sub] = split, hand out, combine; `worker` ("Worker") |
| a repeat that improves the result | `loop` | `head`, 2 to 4 `items` [title, sub] |
| stages on the way to a goal | `road` | `head`, 2 to 5 `items` [title, sub] |
| sort, route, choose | `flow` | `head`, `from`, `hub`, 2 to 4 `items` [title, sub] |
| before and after, A or B with reasons | `versus` | `head`, 2 `items` {"title": "...", "points": ["at most 3, short"], "good": true} |
| 2 to 4 things of equal rank | `cards` | `head`, `items` [object, title, sub] |
| an order of work | `steps` | `head`, 2 to 5 `items` [title, sub] |
| who decides, small to large | `levels` | `head`, 2 to 4 `items` [title, sub], lowest first |
| moments in time | `days` | `head`, 2 to 5 `items` [title, sub] |
| one amount | `number` | `head`, `value` ("€100M+"), `label` |
| a part of a whole | `share` | `head`, `value` (percent), `label`, `rest` |
| compare 2 to 4 amounts of the same unit | `bars` | `head`, `items` [label, value, text, true for the important one], `note`, `max` |
| exact words of a person | `quote` | `quote`, `who`, `icon` |
| a picture from the source | `figure` | `head`, `file`, `credit`, `focus` [[x, y, w, h] in %] |
| opening | `title` | `head`, `sub`, `icon` |
| a contrast or the last line | `words` | `items`: 1 to 4 short lines, `icon` |

The program refuses a video that has 8 scenes or more of these and shows one kind three times in 6 of them, or too few kinds (6 for 14 scenes, 8 for a lesson). Never compare two different units in `bars`.

**Objects** for `icon` and for `cards`:

- Real, photographed (choose these first): compass magnifier toolbox books chess alarm bulb carton camera board microscope clipboard target circuit tape glasses watch megaphone shelf crate trolley barrier lamp plant binder notepads.
- Modelled: car charger plug cup shop building coin page chart laptop chip gear tool battery clock lock flag world idea risk chat.
- Line symbols, last choice: person team check cross search.

**Places.** The program changes the room at each chapter, or after about a minute when there are no chapters: `studio` (light grey), `desk` (oak table at a window), `concrete` (gallery), `night` (dark), `colour` (the brand colour, last words). Name one with `"room": "desk"` only when the story asks for it.

**Camera.** The program goes close to an item when the voice names it and stays on it for 2 seconds or more, then shows the whole again. So put the marks where the words are. `"shots": "one"` keeps one view.

## What it costs

Say these numbers to the owner before you start. The first full lesson (11 minutes 54 seconds, 45 scenes) cost $19.53 and took 4 hours 19 minutes: 54% of the money was one long session that read itself again at each step, and 101 minutes were waits. Then the way of working changed; measured with its first ten scenes (2 minutes 38 seconds):

| Step | Who | Ten scenes |
|---|---|---|
| Story and words, for the whole lesson | `video-maker` (Sonnet) | $0.35, 18 minutes |
| Quiet scenes: real pages | the program | nothing |
| Strong scenes | `set-designer` (Sonnet) | $0.08 a scene, 6.5 minutes for four |
| A strong scene in a new place that is not a desk (a bakery, a machine at a house) | `set-designer` (Sonnet) | $0.13 to $0.16 a scene with one correction, about 19 minutes for three beside other jobs |
| Design review, before the long drawing | one `ui-craft-reviewer` | $0.15, 1 minute |
| Corrections after the review | the same designer: continue it, a new one reads everything again | $0.30 for four scenes, 3.5 minutes. Send all faults in one message |
| Test drawing (`LV set`) | the Mac | 1 minute |
| Final drawing | the Mac | 4 minutes 32 seconds: 1.7 seconds for each second of video, with 4 free cores |

- A lesson of 12 minutes with 45 scenes, 16 of them strong, cost $7.96 and 1 hour 9 minutes up to the first draft (measured: $4.84 for the agents, $3.12 for the session at effort medium). Four strong scenes were ready before that. Corrections after the owner's notes and the final drawing come on top. With busy processors it takes longer: the same drawing took 11 minutes beside other jobs, and small test drawings waited 5 to 10 minutes. So plan the drawing for a quiet hour.
- Opus made the same four scenes for $0.91 and the corrections for $1.53, with the same total marks. So the owner chose Sonnet. When one scene stays weak after a round of corrections, dispatch `set-designer` with `model: opus` for that scene only.
- The drawing uses no model. Run it in the background and do not wait for it in the session.
- The program draws every picture in which something moves, and one in twelve of the others; it calculates the pictures between ([scripts/lv_between.py](scripts/lv_between.py)).
