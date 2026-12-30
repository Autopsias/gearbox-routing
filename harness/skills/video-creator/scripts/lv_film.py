"""make: one small file (film.json) -> the whole video, with no model call between the steps.

film.json says for each scene what the voice says ("say", with [1] [2] where item 1, 2 of the picture appears), which kind of picture
shows it ("show": see KINDS) and which passage of the source supports it ("facts"). From it this module writes script.json, scenes.html
and claims.json, voices the script, repairs the timing faults a program can repair (pace, hold, late reveal), and stops at the first
gate that needs a person or a model. FILM.md is the guide for the one who writes film.json.

    lv.py make DIR --draft    draft/: a small, fast video and one review page. The owner approves this before any final render.
    lv.py make DIR            the final video: render, qa, player. Refuses when film.json changed since the approved draft (--approve NAME).
"""

import contextlib
import hashlib
import io
import json
import math
import re
import subprocess
import tempfile
import time
from pathlib import Path

import lv_render
import lv_set
import lv_studio
from lv_browser import cmd_lint
from lv_common import HERE, load, put, read_json
from lv_flat import ITEMS, MARK, OWN_HEAD, PAGE, FilmError, Scene, flat_draft, icon, section
from lv_narrate import cmd_narrate
from lv_voices import Voices
from lv_project import SCENES_TEMPLATE, STYLES, cmd_init, cmd_lang
from lv_rules import HOLD_BASE, HOLD_PER_NUMBER, PACE, cmd_factcheck, hold_issues, number_issues, pace_issues, said_numbers, screen_number_issues

ROUNDS = 5  # narrate + lint rounds the timing repair may take
SPEED = (0.92, 1.08)  # a voice outside this range sounds slowed or rushed

# ---------------------------------------------------------------- film.json -> the files the engine reads
def look_of(F):
    look = F.get("look", "studio")
    if look not in ("studio", "flat"):
        raise FilmError('"look" is "studio" (real objects) or "flat" (cards and charts)')
    return look


def items_of(sc, n):
    return Scene(sc, n).items() if sc["show"] in ITEMS else []


def check_fault(s):
    """The question at the end of a chapter: the player stops there (FILM.md, "A full lesson")."""
    if s.get("check") is None:
        return
    c, where = s["check"], f'scene {s["id"]}: "check"'
    if not s.get("chapter"):
        raise FilmError(f'{where} belongs on the first scene of a chapter, beside "chapter"')
    text = lambda x: isinstance(x, str) and x.strip()  # noqa: E731
    good = isinstance(c, dict) and text(c.get("ask")) and text(c.get("why")) and isinstance(c.get("options"), list) and 2 <= len(c["options"]) <= 4 and all(map(text, c["options"]))
    if not good or type(c.get("right")) is not int or not 1 <= c["right"] <= len(c["options"]):
        raise FilmError(f'{where} needs "ask", 2 to 4 "options", "right" (the number of the right option, from 1) and "why"')


def check_faults(F):
    """No list of its own: a bad question stops at once, before the look is judged."""
    for s in F["scenes"]:
        check_fault(s)
    return []


def read_film(d):
    p = Path(d) / "film.json"
    if not p.is_file():
        raise FilmError(f"{p} is missing: write it first (FILM.md)")
    try:
        F = json.loads(p.read_text())
    except ValueError as e:
        raise FilmError(f"film.json is not valid JSON: {e}") from e
    if not F.get("scenes") or not F.get("title"):
        raise FilmError('film.json needs "title" and "scenes"')
    ids = [s.get("id") for s in F["scenes"]]
    if len(set(ids)) != len(ids):
        raise FilmError("two scenes have the same id")
    for i in ids:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(i)):
            raise FilmError(f'scene id {i!r}: use small letters, digits and "-" (it names files)')
    for lang in F.get("dubs") or {}:
        if not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", lang):
            raise FilmError(f'"dubs" {lang!r}: use a language code such as "es" or "pt-PT" (it names a folder)')
    root = Path(d).resolve()
    for s in F["scenes"]:
        f = s.get("file")
        if f and not ((root / f).resolve().is_relative_to(root) and (root / f).is_file()):
            raise FilmError(f'scene {s["id"]}: "file" {f!r} is not a picture in the project folder: copy it to assets/ first')
    if faults := check_faults(F) + variety(F["scenes"]) + rhythm(F):
        raise FilmError("\n".join(faults))
    return F


STRONG = {"clear": 1 / 3, "case": 1 / 2, "film": 1.0}  # how many of the own scenes may be strong (STORY.md, "How much story")


EVENTS = {"switch", "chat", "dates"}  # ready pages on which something happens: they do not count as one more list


def rhythm(F):
    """Strong scenes where the story turns, quiet scenes where the viewer reads or compares. A strong scene costs a design, so its number has
    a limit; more than 3 quiet scenes in a row look like slides. A short film (under 6 own scenes) is free."""
    own = [s for s in F["scenes"] if s.get("show") == "own"]
    pages = sum(s.get("show") in PAGE for s in F["scenes"])  # quiet scenes that the program makes by itself
    if len(own) + pages < 6 or not own:
        return []
    if F.get("story") not in STRONG or not F.get("thread"):
        return ['a film of 6 own scenes or more needs "story" (clear, case or film) and "thread", the one real case that runs through it (STORY.md, "How much story")']
    if bare := [s["id"] for s in own if s.get("weight") not in ("strong", "quiet")]:
        return [f'scene {", ".join(bare)}: say "weight": "strong" or "quiet" (STORY.md, "How much story")']
    out, run, strong = [], 0, [s for s in own if s["weight"] == "strong"]
    for s in (s for s in F["scenes"] if s.get("show") == "own" or s.get("show") in PAGE):
        run = 0 if s.get("weight") == "strong" or s["show"] in EVENTS else run + 1
        if run == 4:
            out.append(f'scene {s["id"]}: the fourth quiet scene in a row looks like slides; make one of them strong or cut it')
    if own[0] not in strong or own[-1] not in strong:
        out.append("the first and the last own scene must be strong: the case opens the film and closes it")
    most = max(2, math.ceil(STRONG[F["story"]] * (len(own) + pages)))
    if len(strong) > most:
        out.append(f'{len(strong)} strong scenes of {len(own) + pages}; "story": "{F["story"]}" allows {most}. Keep the ones where the story turns')
    return out


def variety(scenes):
    """What makes a long video look the same all the time: one ready kind of picture again and again. Under 8 such scenes it does not matter,
    and scenes in the film's own place ("own") do not count: they are made for this film."""
    scenes = [s for s in scenes if s.get("show") != "own"]
    kinds, out = [s.get("show") for s in scenes], []
    if len(kinds) < 8:
        return out
    for i in range(len(kinds)):
        if kinds[max(0, i - 5) : i + 1].count(kinds[i]) > 2:
            out.append(f'scene {scenes[i]["id"]}: the third "{kinds[i]}" in 6 scenes; show this idea with another kind (FILM.md, "The ready kinds")')
    need = min(8, 3 + len(kinds) // 4)  # there are 8 real pages: a lesson must not need the other kinds to pass
    if len(set(kinds)) < need:
        out.append(f"{len(set(kinds))} kinds of picture in {len(kinds)} scenes; use at least {need}")
    return out


def sections(scenes):
    """The page of each scene; every scene that breaks a limit is named in one message (one at a time cost each writer 5 to 8 runs)."""
    out, faults = [], []
    for n, sc in enumerate(scenes, 1):
        try:
            out.append(section(sc, n))
        except FilmError as e:
            faults.append(str(e))
    if faults:
        raise FilmError("\n".join(faults))
    return out


def compile_film(d, F, full=False):
    """Writes script.json, scenes.html, claims.json. The tails and the speed that an earlier timing repair found are kept."""
    d = Path(d)
    if not (d / "script.json").exists():
        cmd_init(d, F.get("theme"), "modern")
        put(d, "script.json", json.dumps({**load(d), "speed": SPEED[0], "scenes": []}))  # Kokoro at 1.0 is too fast for PACE: start slow, save a round
    S = load(d)
    old = {} if full else {s["id"]: s for s in S["scenes"]}
    look = look_of(F)
    if look == "studio":
        for n, sc in enumerate(F["scenes"], 1):
            for name in ([sc.get("icon")] if sc.get("show") in OWN_HEAD else []) + [i.get("icon") for i in items_of(sc, n) if sc.get("show") == "cards"]:
                icon(name, f"scene {sc.get('id') or n}: \"icon\"")
    S.update(title=F["title"], style="modern", look=look, fps=24 if look == "studio" else 30, pronounce=F.get("names", {}), caption_replace=F.get("say_as", {}))
    S.update({k: F[k] for k in ("voice", "music", "music_volume", "source", "source_checked", "lesson") if F.get(k)})
    secs = sections(F["scenes"])
    S["scenes"], claims = [], []
    for sc in F["scenes"]:
        x = {"id": sc["id"], "purpose": sc.get("why", ""), "layout": sc["show"], "visual": sc.get("head", ""), "narration": MARK.sub(lambda m: f"[[m{m[1]}]]", sc["say"])}
        if sc.get("chapter"):
            x["chapter"] = sc["chapter"]
        if sc.get("check"):
            x["check"] = sc["check"]
        if old.get(sc["id"], {}).get("narration") == x["narration"] and "tail" in old[sc["id"]]:
            x["tail"] = old[sc["id"]]["tail"]
        S["scenes"].append(x)
        for i, f in enumerate(sc.get("facts") or [], 1):
            f = f if isinstance(f, dict) else dict(zip(("said", "passage", "note"), f))
            claims.append({"id": f"{sc['id']}-{i}", "scene": sc["id"], "said": f.get("said", ""), "on_screen": f.get("on_screen", ""), "source": f.get("source") or F.get("source", ""), "passage": f.get("passage", ""), "verdict": "derived" if f.get("note") else "supported", "note": f.get("note", "")})
    page = SCENES_TEMPLATE.replace("__BRAND__", json.dumps(S.get("brand") or False)).replace("<body>", f'<body class="{STYLES["modern"]}">')
    page = re.sub(r"<section[\s\S]*</section>", lambda _: "\n".join(secs), page).replace("</head>", f"<style>{(HERE / 'design' / 'film.css').read_text()}</style></head>")
    put(d, "script.json", json.dumps(S, indent=2, ensure_ascii=False))
    put(d, "scenes.html", page)
    put(d, "claims.json", json.dumps({"claims": claims}, indent=1, ensure_ascii=False))
    for lang, D in (F.get("dubs") or {}).items():
        write_dub(d, S, lang, D)
    return S


def write_dub(d, S, lang, D):
    """LANG/script.json from film.json "dubs": {"es": {"say": {scene id: text}, "say_as": {}, "names": {}}}: the same scenes in another language."""
    missing = [s["id"] for s in S["scenes"] if not (D.get("say") or {}).get(s["id"])]
    if missing:
        raise FilmError(f'"dubs" {lang}: no text for scene {", ".join(missing)}')
    if not (d / lang / "script.json").exists():
        cmd_lang(d, lang)
    X = load(d / lang)
    X.update(title=D.get("title", S["title"]), speed=1.0, pronounce=D.get("names", {}), caption_replace=D.get("say_as", {}))
    X["scenes"] = [{**{k: v for k, v in s.items() if k != "tail"}, "narration": MARK.sub("", D["say"][s["id"]])} for s in S["scenes"]]
    put(d, f"{lang}/script.json", json.dumps(X, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- timing repair
def fit_timing(d):
    """narrate + lint until no fault is left that only needs time: a longer tail for a short hold or a late reveal, another speed for the pace.
    Returns the lint issues that remain."""
    d, issues = Path(d), []
    for _ in range(ROUNDS):
        with contextlib.redirect_stdout(io.StringIO()):  # its cue list is long, and the one who runs make pays for each line it reads
            cmd_narrate(d)
        S, T = load(d), read_json(d / "timing.json")
        nums, longer = said_numbers(S), {}  # scene id: seconds its tail needs on top
        if S.get("look") == "studio":  # an object is in its place 1.2 s after its word
            built = {s["id"]: max([s["start"] + 1.5, *(v + 1.2 for v in s["cues"].values())]) for s in T["scenes"]}
            issues = pace_issues(S, T) + number_issues(S) + screen_number_issues(d) + hold_issues(S, T, built)
            longer = {s["id"]: 0.9 - (s["end"] - built[s["id"]]) for s in T["scenes"] if s["end"] - built[s["id"]] < 0.85}
        else:
            issues = cmd_lint(d, quiet=True)
        for i in issues:
            m = re.search(r"holds ([\d.]+)s", i["detail"]) if i["kind"] == "hold" else None
            late = re.search(r"finishes at ([\d.]+)s.*ends at ([\d.]+)s", i["detail"]) if i["kind"] == "late-reveal" else None
            more = HOLD_BASE + HOLD_PER_NUMBER * len(nums[i["scene"]]) - float(m[1]) + 0.1 if m else 0.9 - (float(late[2]) - float(late[1])) if late else 0
            if more > 0:
                longer[i["scene"]] = max(longer.get(i["scene"], 0), more)
        # speed: with V seconds of voice and the rest pauses, the wanted length fixes the speed in one step (each step voices every scene again)
        words, speed = sum(x["words"] for x in T["scenes"]), S.get("speed", 1.0)
        wpm = words / T["duration"] * 60
        if not PACE[0] <= round(wpm) <= PACE[1] or longer:
            voice = sum(x["end"] - x["start"] for sc in T["scenes"] for x in sc["sentences"])
            pauses, total = T["duration"] - voice + sum(longer.values()), words / (sum(PACE) / 2) * 60
            want = min(SPEED[1], max(SPEED[0], speed * voice / max(1.0, total - pauses)))
            after = words / (voice * speed / want + pauses) * 60
            if after > PACE[1]:  # the voice is as slow as it may be: the rest of the time goes into the pauses between scenes
                more = (total - voice * speed / want - pauses) / len(T["scenes"])
                longer = {x["id"]: longer.get(x["id"], 0) + more for x in T["scenes"]}
            if abs(want - speed) > 0.012:
                S["speed"] = speed = round(want, 3)
        for sc in S["scenes"]:
            if sc["id"] in longer:
                sc["tail"] = round(sc.get("tail", S.get("tail", 1.0)) + longer[sc["id"]], 2)
        changed = bool(longer) or speed != load(d).get("speed", 1.0)
        if not changed:
            break
        put(d, "script.json", json.dumps(S, indent=2, ensure_ascii=False))
    return issues


# ---------------------------------------------------------------- draft
def film_hash(d):
    """What the owner approves: everything except the other languages, which come after the approval."""
    F = read_json(Path(d) / "film.json")
    F.pop("dubs", None)
    own = "".join(p.read_text() for p in lv_set.files(d) if p.is_file())  # the places of the film are part of what the owner saw
    return hashlib.sha256((json.dumps(F, sort_keys=True) + own).encode()).hexdigest()[:16]


def cmd_draft(d, F):
    """draft/draft.mp4 (small, fewer pictures a second) and draft/index.html with the video, the script and the facts."""
    d, T = Path(d), read_json(Path(d) / "timing.json")
    o = d / "draft"
    o.mkdir(exist_ok=True)
    pic = o / "picture.mp4"
    if look_of(F) == "studio":
        job = lv_studio.prepare(d, F, items_of)
        lv_studio.draw(d, job, lv_studio.DRAFT)
        lv_studio.join(d, job, F, lv_studio.DRAFT, pic, 26)
    else:
        flat_draft(d, T, pic)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(pic), "-i", str(d / "narration.wav"), "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", str(o / "draft.mp4")], check=True)
    pic.unlink()
    from lv_draft_page import write_page

    write_page(d, F, T, o)
    put(o, "film.sha", film_hash(d))
    return o


def studio_render(d, F, voices):
    """video.mp4 of the studio look: the drawn picture, the voice at -16 LUFS, soft subtitles and chapters, as render makes them for a flat video."""
    d, S, T = Path(d), load(d), read_json(Path(d) / "timing.json")
    job = lv_studio.prepare(d, F, items_of)
    lv_studio.draw(d, job, lv_studio.FINAL)
    with tempfile.TemporaryDirectory(prefix="lv-") as tmp:
        tmp = Path(tmp)
        lv_studio.join(d, job, F, lv_studio.FINAL, tmp / "video.mp4")
        lv_render.loudnorm(str(d / "narration.wav"), str(tmp / "voice.wav"), kbps="192k")
        audio = lv_render.mix_music(S, str(tmp / "voice.wav"), tmp) if S.get("music") else str(tmp / "voice.wav")
        lv_render.write_ffmeta(S, T, tmp / "chapters.ffmeta")
        meta = ["-metadata", f"title={S['title']}", "-metadata", "comment=AI-generated narration and visuals" + (". 3D objects and surfaces: Poly Haven (CC0)" if job["real"] or job["surface"] else "")]
        lv_render.mux_soft(d, tmp, audio, d / "video.mp4", "eng", meta, T["duration"])
    t = T["scenes"][0]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t['end'] - 0.6:.2f}", "-i", str(d / "video.mp4"), "-frames:v", "1", str(d / "thumbnail.png")], check=True)
    voices.wait()
    if load(d).get("dubs"):  # read again: the voices were listed while the pictures were drawn
        lv_render.cmd_tracks(d)


# ---------------------------------------------------------------- make
def report(issues, limit=25):
    bad = [i for i in issues if i["level"] == "FAIL"]
    for i in bad[:limit]:
        print(f"FIX {i.get('scene', '')} {i['kind']}: {i.get('el', '')} {i.get('detail', '')}"[:260])
    if len(bad) > limit:
        print(f"... and {len(bad) - limit} more")
    return bad


def cmd_make(d, draft=False, approved_by=None, full=False):
    """True when the asked result is ready; else the printed FIX lines say what film.json needs."""
    t0, d = time.time(), Path(d)
    F = read_film(d)
    if not draft:
        sha = d / "draft" / "film.sha"
        if not sha.exists() or sha.read_text() != film_hash(d):
            print("STOP film.json has no draft of this exact version: run lv.py make DIR --draft, show draft/index.html to the owner, then make again")
            return False
        if not approved_by and not (d / "draft" / "approved.txt").exists():
            print('STOP the owner has not approved this draft: show draft/index.html, then run lv.py make DIR --approve "NAME: their words"')
            return False
        if approved_by:
            put(d / "draft", "approved.txt", f"{film_hash(d)} {approved_by}\n")
        elif not (d / "draft" / "approved.txt").read_text().startswith(film_hash(d)):
            print('STOP the approval is for an earlier version: show the new draft, then run lv.py make DIR --approve "NAME: their words"')
            return False
    S = compile_film(d, F, full)
    issues = fit_timing(d)
    bad = report(issues) + report(cmd_factcheck(d, load(d), quiet=True))
    if bad:
        print(f"make stopped after {time.time() - t0:.0f}s: {len(bad)} fault(s) in film.json to fix, then run the same command again")
        return False
    T = read_json(d / "timing.json")
    if draft:
        o = cmd_draft(d, F)
        print(f"DRAFT READY in {time.time() - t0:.0f}s: {o / 'index.html'} ({T['duration']:.0f}s, {len(S['scenes'])} scenes). Show it to the owner; render nothing before the approval")
        return True
    from lv_package import cmd_phone, cmd_player
    from lv_qa import cmd_qa

    with Voices(d, F.get("dubs") or {}, full) as voices:
        if look_of(F) == "studio":
            studio_render(d, F, voices)
        else:
            voices.wait()  # the flat render joins the tracks itself
            lv_render.cmd_render(d, full=full)
    ok = cmd_qa(d, full)
    cmd_player(d, full)
    if not F.get("lesson"):  # a course shows the player; the small copy took over 10 minutes for 13 minutes of film (`lv.py phone DIR` makes it)
        cmd_phone(d)
    print(f"{'VIDEO READY' if ok else 'QA FAILED (see qa.md)'} in {time.time() - t0:.0f}s: {d / 'video.mp4'}, player {d / 'player' / 'video.html'}")
    return ok
