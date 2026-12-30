# set.py: the place and the objects of one film

The objects of a film come from its content. A viewer who sees one frame without sound must be able to guess the subject, and a film about another subject gets other objects. You write them as Blender Python in `DIR/set.py`; `film.json` names the scenes that use them (`"show": "own"`). The program supplies materials and real objects (photographed), light, camera, titles, voice times and checks.

`LV` means `python3 ~/.claude/skills/video-creator/scripts/lv.py`.

## First rule: the real thing, never a metaphor

Show what the sentence is about as it is in reality. The owner refused judo throws for a learning method ("childish"), a robot arm for a program that sorts messages ("I really don't like too much the methaphor of the assembly line") and drawn people.

- **A thing you can touch:** show it: the car, the plug, the belt, the building.
- **Software, rules, data:** show what a person really sees: the message with its real words, the letter, the page, the chart with the true numbers.
- **A change is the real change:** the label lands on the message, the page opens, the bar grows. No machine, hand, gate or worker that stands for a program.
- **Each film has its own place and its own main object,** never those of an earlier film. A computer screen is the easy answer: use `display()` only when the case itself happens at a computer.
- Test: can a viewer name each thing with the word that the voice uses for it? If you need "this stands for", choose another thing.

You make the strong scenes, and the quiet `own` ones when there are any. The real pages between them (`settings`, `table`, `chat`, `choice` and so on) come from the program: `LV set` shows them in the same sheet, so your scenes must look different from the page before and after.

## The place: where it really happens, in its real size

A film about a contract lives on a desk. Every other subject has a better place: bread on the steel worktop of a bakery with white tiles, a heat pump on the paving at a plaster wall, a charger on asphalt in front of brick, a lesson on a school desk. The owner saw a house, an oven and bread that a model had built from plain shapes on a wooden desk: they look like toys. So:

1. **The place is photographed material.** Give `table()` or `ground()` surfaces of the library, for what lies under the things and for the wall. A plain colour is right only for a painted wall, frost or snow.
2. **Take the things from the library first** (`scan`), in their true size, and build only what the library does not have. What you build gets library materials (`surface("brick")`, `surface("metal sheet")`) or paint and metal with a real roughness, many thin parts, true proportions in cm, edges of 1 to 3 mm. Bread, fruit, plants and cloth cannot be built from shapes: take the real one or choose another thing that tells the same.
3. **Show the part of a big thing where the action is, never the whole as a model.** Not a house: its wall with the heat pump, the pipe that goes in, a corner of the window. Not a factory: one machine. Not a street: one parking place. The big thing runs out of the picture on two sides, and the camera stands at the height of a person's eyes or lower: pitch 6 to 16.
4. **What nobody can see is not drawn.** No arrows for air, waves for heat, lines for steam or glowing liquid in a pipe. Show what a person sees or measures there: the fan turns, frost melts from the fins, the thermometer rises, the hand of the meter moves. Or open the real part and go near.
5. **The quiet pages of the film stand in your place too.** Write `PLACE = dict(top="steel", light="day", wall="white tiles")` at the top of `set.py` (only these three, only plain texts): the program lays the tables, chats and settings pages of the film there. It is a table in this place, not dark and not white (the paper is white), and its wall and light are those of your scenes. Your own scenes may say `table(**PLACE)`.

**Surfaces:** wood, boards, pale boards, parquet, plywood · concrete, plaster, white plaster, brick, yellow brick · white tiles, floor tiles, limestone, granite · asphalt, paving, hexagon paving, cobbles, gravel · roof, metal sheet, container (green steel), rubber · linen (pale blue), leather, velvet (red). For a table also ash, oak, walnut, grey, white, graphite, steel.

**Objects for `scan`** (width x depth x height in cm):

- Food, kitchen: croissant 20x8x6 · buns 3 pieces, 12x11x6 each · cake 23x23x10 · bananas 5 pieces · apple 10 · lemon 7x7x10 · tea set 10 pieces · cutting board 45x25x4 · basket 38x30x12 · stove (white, glass door) 50x65x86
- Rooms: armchair 82x99x102 · lounge chair 101x119x117 · coffee table 120x60x39 · sideboard 244x52x68 · shelf 59x50x214 · cube shelf 108x37x156 · wooden table 113x71x80 · school chair 57x68x101 · school desk 71x55x88 · plant 59x63x135 · leafy plant 70x66x84 · small plant 17x18x27 · ceiling lamp 43x43x95 (hang it with z) · lamp (orange desk lamp) 20x61x89 · wall clock 32x5x32 · projector screen 109x92x180 · board (chalk board) 92x76x151
- Outside: garden table with two chairs 183x78x86 · fern 4 pieces · boots 4 pieces, 37 high · gloves · watering can 19x45x20 · hose 47x25x56 · covered car 179x438x141 · tyre 60x16x60 · barrier 155x64x83
- Work, building, laboratory: ladder 66x18x213 · drill 18x5x19 · screwdriver · tape · toolbox 40x29x35 · fuse box 40x46x50 · wet floor sign 30x36x63 · generator 82x56x58 · plastic crate (yellow) 51x41x25 · crate (closed wooden box) 83x41x35 · carton 39x52x34 · trolley 59x69x140 · camera, wall camera 14x39x21 · led bulb, bulb 6x6x10 · microscope 21x50x46 · lab glass many pieces · circuit 40x40x8 · megaphone
- Office, people: clipboard 23x34x4 · notepads · pens 9 pieces · binder · books 55x16x24 · chess 55x55x11 · glasses 16x15x5 · magnifier · alarm 13x7x17 · watch, digital watch · compass · target · binoculars 17x29x8 · wheelchair 82x109x110 · lifebuoy 78x16x84 · life jacket 70x18x99

A strong scene that is not at a desk, complete (8 units = the fuse box is 5 wide, the ladder 27 high):

    PLACE = dict(top="oak", light="studio", wall="white plaster")

    def cellar():
        ground("floor tiles", "studio", "white plaster", cm=8, back=5)
        fuses = scan("fuse box", 1.5, 3.6, z=14)
        for x in (1.0, 1.8):
            wire([(x, 4.7, 0), (x, 4.7, 14.2)], 0.12, mat("pipe", "#9aa0a8", rough=0.35, metal=1.0))
        scan("ladder", -4.5, 3.4, 8)
        scan("toolbox", 5.4, 1.2, -18)
        closer(mark(1) - 1.2, fuses, pitch=8)
        closer(END - 2.2)
        seen(1.5, 3, 0, 12, 3, 20)
        return -18, -9, 12, FULL

## The look: fill in this template before you write code

Think as the director of a product film, not as a builder of slides. Put these lines at the top of `set.py`, filled in. They cost 200 words and decide everything after them.

    """LOOK
    place:  one real place where this subject happens: what lies under the things (steel, paving, oak), the wall behind, the light
    size:   table() for things that a hand holds; ground(cm=) for things that people stand beside
    case:   the 3 or 4 real things of the story. They come back in every scene and always look the same
    hero:   the one picture that sells the film: which scene, what fills it, what the light does there
    scene | its one hero | first picture | the camera goes near to | what happens, on which word
    """

**What makes a picture look expensive** (from product films and art-direction guides, checked on our own lesson: in 4 of 10 scenes the owner preferred an older version that kept these rules over a newer one with larger words):

1. **Light, not detail.** A low sun, warm, with cool shadows: `table()` and `ground()` make it, through a window or outside, and keep the shadows of the window off the words that count. Even light looks like a diagram.
2. **A place with depth.** Every strong scene begins with a picture of the whole place, pitch 20 to 38: the table or the ground runs back to the wall, standing things throw long shadows on it.
3. **Real things at their real size, complete.** A contract has a letterhead, clauses, small print, signatures and more sheets under it: `document()`. A sheet with three giant lines is a slide, not a paper.
4. **The camera makes the words large, not the print.** Show the whole place first. When the voice comes to the words, `closer(second, line)` goes near, until the line fills the picture and the rest falls out of focus; `closer(second)` goes back. This gives a rich picture and words that a phone can show. One or two such moves in a scene; they end before the voice reads the line.
5. **One hero in each picture, and it is large.** In the picture of the whole place it fills a third of the width or more and stands a third from the left or right edge. At most 3 other things, smaller, near it as on a real desk, none in a row; a thing that this scene does not need stays out, also when it was in the scene before. Close up the group until the things nearly touch, and give `seen` only the group.
6. **The title stands in the upper left corner.** Put the tall thing (laptop, screen, calendar, box) on the right, beside the title: there it may reach the top of the picture, and the camera comes nearer by itself. Flat things lie on the left, under the title.
7. **Few colours, true materials.** On a desk pale tops (ash, white, grey, steel) look the most modern and let white paper shine; oak and walnut are for a second place or an evening. Two photographed surfaces in one place are enough, a calm one behind the title. Wood, paper, metal, glass, stone; the accent `P["accent"]` only for what the voice names now.
8. **Change the size of the view.** In three scenes one after the other: a whole place, one thing, one line very near. Change the height of the camera too: 20 to 38 for a place, 50 to 65 for a page. In a near view each other thing is whole or out of the picture.
9. **One moment of surprise for each chapter, the rest calm.** Choose one: begin very near on a telling detail and draw back (`closer(T0, thing)`, then `closer(second)`); the sunlight moves over the desk while time passes, and the day ends (`sun_goes` with `dusk=True`); a dark desk, top graphite or walnut, with `"dark": true` for this scene in `film.json`; a thing that stands and is seen from low, 18, so it looks large. Nothing else moves in the half second before it and in the second after it.
10. **Movement as in reality:** one thing at a time, when the voice names it, soft start and end. If the voice speaks for more than 4 seconds before item 1, let the camera or a small thing already move.

**Signs of a cheap picture. Correct each one that you see:** no shadow, or the same grey everywhere; a sheet with only a heading; equal cards in a row; a small thing on a large empty table; words as large as a poster on a thing that has small print in reality; a thing that floats, or that is cut off for no reason; a thick rounded toy shape; a whole house, shop or car as a small model; food or plants from plain shapes; drawn arrows, waves, steam; glow, particles, floating icons; two pictures one after the other that you could exchange.

## The file

Begin with `from kit import *`, `from stage import *`, `from parts import *` and `from things import *`, in this order. Build the place in one function that every scene calls; a scene adds and moves only what it needs. End with `SCENES = {"scene id": function}`. A scene starts in the state in which the scene before it ended.

Each function returns the view: `return turn_start, turn_end, pitch, FULL` in degrees (turn -40 to 40 with a difference of 6 to 14, pitch 6 to 72). `FULL` keeps the title free. It frames the box or boxes of `seen(x, y, z, w, d, h)` (centre of its foot, width, depth, height): give the group of things, tight, and a tall thing in its own box, so it can stand beside the title. Without `seen` the program frames every word at the end of the scene and the things beside them. The title goes away while the camera is near.

x = right, y = away from the camera, z = up, the ground is z = 0.

| Helper | Does |
|---|---|
| `mark(i)`, `T0`, `END` | the second at which the voice names item i: the first item is `mark(1)`, never `mark(0)`; the first and the last second of the scene. Build every time from these three, never from a fixed number |
| `box(w,d,h,mat,(x,y,z),bevel)`, `rbox(w,d,h,r,mat,seg)`, `cyl(r,h,mat,(x,y,z),rot)`, `prism(points,h,mat)`, `lathe(profile,mat)`, `plane(w,h,mat)` | shapes; `box` stands on z, `rbox` and `cyl` are centred |
| `ribbon(points,sides,ups,width,thick,mat)`, `wire(points,radius,mat)` (from `objects`) | belts and roads; cables and lines |
| `grp(*objects)` | one parent, so the parts move together |
| `mat(name,colour,rough=,metal=,coat=,emit=,emit_col=,alpha=)`, `clay(name,colour,rough)` | a material; one name for each colour |
| `lit(name,[(second,colour)],strength)`, `fade(mat,[(second,colour)])` | a light, or a colour, that changes |
| `label(text,height,colour,(x,y,z),up=True,fit=width,align=0,glow=0)` | print on an object; `up=True` faces the camera |
| `anim(object, lambda f: ((x,y,z),(rx,ry,rz)))`, `span(f,a,b)`, `smooth(k)` | a position for each frame; 0 to 1 between two seconds; soft start and end |
| `closer(second, line, line)`, `closer(second, thing)`, `closer(second)` | from this second the camera goes in 1.6 seconds to these lines or this thing; without them back to the whole place. `pitch=` when 50 is wrong |
| `drop(object,(x,y,z),second)`, `show(object,second)`, `gone(object,second)` | falls into place; appears; goes away |

Not allowed: Boolean modifiers, physics, particles, files, downloads, other imports. The program refuses them. Keep a scene under about 400 objects.

## Parts for words and data: `from parts import *`

A screen, sheets, labels and bars, all with the same light and print. They are paper and letters, not pictures: the words and the action come from the film. Build **quiet** scenes only from them. In a **strong** scene they show the screen or the page, and you add the real object of the story (the parcel, the car, the belt).

| Part | Does |
|---|---|
| `display()` | only for a case that happens at a computer: a thin display on an empty desk, 17 wide, 8 high; `["base"]` is the parent of a real object beside it |
| `frame(x0, x1, y0, y1, n)` | which part of the display the picture shows; n = distance in front of it |
| `plate(M, name, x, y, w, h, [(second, distance, size, lit), ...])` | a plate on the display that comes forward (0.45 to 1.25) when the voice speaks about it and goes back (0.05) after |
| `sheet(name, x, w, h, y=, turn=, dark=, at=)` | a large sheet on the ground without display or desk; `dark=True` for what the program holds; `at` = second at which it slides in. It calls `seen` itself |
| `head(Q, words)` | the name of a page with a thin line; returns the height for the first line of text |
| `lines(Q, [words], y, h=, when=[seconds])` | lines of text in one size; returns them |
| `text(Q, words, h, x, y, col)` | one printed line; 0, 0 is the middle of the surface |
| `under(Q, line, a, b)` | an accent line grows under a line: the voice speaks about these words |
| `tag(Q, words, x, y, second, m="acc")` | a label lands on the surface (`"ink"` = dark) |
| `bar(Q, x, y, w, share, second)` | a grey bar that fills; only for a share or a time that the source gives, because a length is a number |
| `come(Q, [parts], second)`, `leave(object, second)`, `tick(Q, x, y)` | appear together and settle; go away; the strokes of a check mark |

## Common things: `from things import *`

Ready, sharp and tested. Take them for what is common in every film, and spend your work on the case: its own place, its main object, its events. On a table 1 unit = 3.75 cm; a thing is a surface, so `text`, `under`, `tag`, `come` and `tick` work on it.

| Thing | Does |
|---|---|
| `table(top="ash", light="day", wall="#bfb5a6")` | clears the room, builds a table and the wall behind it; 1 unit = 3.75 cm. Light: day and evening (a window), studio (even), outside (sun and sky), cloudy. Call it first. Walnut and graphite need `"dark": true` in `film.json` |
| `ground(under="boards", light="outside", wall="plaster", cm=10, back=8)` | the same for a floor, a yard or a street that runs to the wall at y = back. 1 unit = `cm` centimetres: 4 for a stove, 10 for a machine or a door, 25 for a car. `wall="sky"`: open country. Paper and screens keep their size in units, so show them in a scene with `table()` |
| `scan(name, x, y, turn=0, z=0, k=1, part=None)` | a real object of the library in its true size, its foot at z; for a set of pieces `part=0` is the one at the left. Use it for `closer`, `anim`, `show`, `drop` like any other object |
| `surface(name, k=1, turn=0)` | a photographed material for a shape that you build; `turn=90` when the rows of a flat piece run the wrong way |
| `sun_goes(a, b, dusk=False)` | the light of the window goes over the desk from second a to b: time passes. With `dusk=True` the day ends: golden sun, darker room, bright screens; the strongest change of light in a film |
| `document(firm, title, [line, ...], sign=(who, who), n=, turn=, x=, y=)` | a real document, 5.6 x 7.92, with small print and signatures. `["words"][line]` for `under` and `closer`. A line that begins with a digit is a clause heading |
| `tablet(w, h, x, y)`, `phone(x, y, turn, k=)` | a screen that lies on the table, 19.2 x 8.4, or a phone 1.86 x 4 (k = 1.8 when the scene happens on it) |
| `laptop(x, y, turn)` | an open laptop; returns its standing screen, 8 x 5.2 |
| `app(Q, name, a, b)` | the window of a chat program on a laptop or tablet: name, other conversations, the field to write in. Print between them with `say`; `["left"]`, `["right"]`, `["top"]` are the edges |
| `page(Q, colour, a, b)` | a lit page on a screen from second a to b; print on it with `say(S, words, h, x, y, t=)`, forms with `form(S, x, y, w, h, colour)` |
| `settings(S, title, [(name, value)], [second, ...])` | a real settings page; the row that the voice speaks about is lit |
| `call(Q, who, state, a, b, live=)` | a phone call with its buttons |
| `paper(w, h, n)`, `put(Q, words, h, x, y)`, `rule(Q, x, y, w)` | n sheets; print; a thin line. `put(minor=True)` for print that nobody must read |
| `table_of(Q, [(name, value, value)], x, y, when=[seconds])` | a printed table, x = the left edge of each column |
| `card(x, y, w, h, [words])`, `note(x, y, [words])`, `notepad(x, y, [words])` | a slip, a sticky note, a ruled pad; `["lines"]` for `under`, `strike(Q, line, a, b)` |
| `badge(x, y, name, firm)`, `pen(colour)`, `book(x, y, w, h, d, colour)`, `folder(x, y, words, opens=)`, `calendar(x, y, year, month)` | small things of a desk; `circle(Q, *day(year, month, d), 0.42, a, b)` marks a day |
| `desk_calendar(x, y, [(year, month), ...], [second, ...])` | a month calendar that stands on the desk; a leaf turns over at each second. Returns the leaves: `circle(leaf, *day_of(year, month, d), 0.42, a, b)` |
| `clock(Q, time, day)` | a phone at rest: the time and the day |
| `stamp(Q, words, x, y, second)` | a stamp leaves its print, and is gone one second later |
| `lay(Q, x, y, turn, second)`, `move(Q, [(second, (x, y, z), (rx, ry, rz))])`, `face_down(x, y, turn)` | glides in at a second; goes to another place, for example a phone on its glass |

A strong scene, complete:

    def letter():
        table("walnut", "evening")
        q = document("Harbour Homes", "RENT FROM MARCH", ["Dear Mr Silva,", "1. Your new rent", "The new rent is 940 euros.", "2. Your answer", "Please answer by 15 January."], ("For the owner",), 3, 4, -3.0, 0)
        rent, day = q["words"]["The new rent is 940 euros."], q["words"]["Please answer by 15 January."]
        clock(phone(3.4, 1.2, -9), "07:55", "Monday")
        lay(pen(), 2.4, -2.6, 24)
        closer(mark(1) - 1.4, rent)
        under(q, rent, mark(1) + 0.3, mark(1) + 1.2)
        closer(mark(2) - 1.4, day)
        under(q, day, mark(2) + 0.3, mark(2) + 1.2)
        closer(END - 3)
        seen(0, 0, 0, 12.4, 7.6, 0.3)
        return -11, -2, 34, FULL

## How to work

1. Read `DIR/film.json`. Read `studio/things.py` once for the exact arguments, in the skill folder. Read `studio/stage.py` or `studio/kit.py` only for a shape that you build yourself. Read nothing else, above all not the program that draws and checks: what it reports is all that you need.
2. Decide the place and its few objects. Write `set.py` in one go.
3. `LV set DIR` (timeout 600000; it waits for free cores). It makes the voice first when `film.json` is newer, then `DIR/set.jpg`: a row for each scene: its beginning, each place that the camera goes to, its end. `LV set DIR ID ID` draws only those scenes. Under `CHECK` it lists every word that is too small, covered or cut off, and the scenes that look the same: correct them, but never by larger print on a real thing. Go nearer.
4. Look at `set.jpg` and answer these, then correct everything in one edit and draw again. At most 3 drawings.
   - Small, as on a phone: do you see the hero of each picture at once?
   - Does each strong scene show a place with light, shadow and depth, and later one line very near?
   - Without the title: can you name the subject and the place? Could the same table stand in a film about another subject? Then it is the wrong place.
   - Does anything look like a toy? Take the real one from the library, go nearer, or show another part.
   - Would the maker of a product film put this picture on the first page? Which one is the weakest? Change that one first.
   - Which signs of a cheap picture do you see? Does something cover, touch or cut a word?

## A long lesson

Each chapter of a lesson gets its own place that belongs to the same case (the desk, the meeting room, the home, the train). One helper builds each chapter in its own file, all at the same time: `DIR/set.py` for the first chapter, `DIR/set-2.py` for the second and so on. Each file is complete, with its place and its `SCENES`; the program joins them. In a chapter:

- The first and the last scene of a chapter are strong, most others are quiet and come from the parts.
- The main object of the case (the contract, the car) looks the same in every chapter: take its function word for word from the prompt or from `set.py`.
- The next lesson of the course does not copy this place: it gets its own, made for its own case.
