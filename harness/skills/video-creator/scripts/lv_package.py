"""player and package: the review player and the reader files."""

import base64
from html import escape

import lv_cache
import lv_theme
from lv_common import ENGINE_VERSION, HERE, LANG_NAMES, load, probe, sh
from lv_render import chapters_of
import json
import os
import re
import shutil
from pathlib import Path

# ---------------------------------------------------------------- lesson files: review player + reader package
MB15 = 15 * 1024 * 1024  # an Artifact accepts at most 15 MB per file
# the encode settings of encode_picture / encode_voice, part of every record: a change makes the file again
CHAPTER_ENCODE = {"picture": {"codec": "libx264", "preset": "slow", "kbps": 300, "g": 60}, "voice": {"codec": "aac", "kbps": 64, "ac": 1}}
MASTER_FILES = (
    "video.mp4",
    "thumbnail.png",
    "script.json",
    "scenes.html",
    "brief.md",
    "qa.md",
    "qa.json",
    "timing.json",
    "storyboard.md",
    "transcript-en.txt",
    "captions.srt",
    "captions.vtt",
)


def parse_vtt(text):
    cues = []
    for b in text.split("\n\n"):
        m = re.search(r"(\d+):(\d+):([\d.]+) --> (\d+):(\d+):([\d.]+)\n([\s\S]*)", b)
        if m:
            g = m.groups()
            cues.append(
                [round(int(g[0]) * 3600 + int(g[1]) * 60 + float(g[2]), 2), round(int(g[3]) * 3600 + int(g[4]) * 60 + float(g[5]), 2), g[6].strip()]
            )
    return cues


def chapters_with_checks(S, T):
    """The chapters, each with the question that the player asks at its end ("check" on the first scene of the chapter)."""
    at = {round(t["start"], 3): sc["check"] for sc, t in zip(S["scenes"], T["scenes"]) if sc.get("check")}
    return [{**{k: c[k] for k in ("title", "start", "end")}, **({"check": at[c["start"]]} if c["start"] in at else {})} for c in chapters_of(S, T)]


def lesson_data(d, S, T):
    """What every reader needs, as one dict: written to lesson.js / lesson.json by `package`, inlined in the review player by `player`."""
    d = Path(d)
    L = S.get("lesson") or {}
    langs = [S.get("lang", "en")] + S.get("dubs", [])
    lid = f"{L['slug']}/l{L['n']}" if L.get("slug") and L.get("n") else re.sub(r"[^a-z0-9]+", "-", S.get("title", "lesson").lower()).strip("-")
    st = lv_theme.choose(d).settings
    return {
        "id": lid,
        "title": S.get("title", ""),
        "brand": S.get("brand", ""),
        "kicker": " · ".join(x for x in [st["kicker_prefix"], *(L.get(k) for k in st["kicker_fields"])] if x) if L else "",
        "lesson": {"n": L.get("n", 1), "of": L.get("of", 1)},
        "source": S.get("source", ""),
        "sourceChecked": S.get("source_checked", ""),
        "duration": round(T["duration"], 2),
        "chapters": chapters_with_checks(S, T),
        "voices": {lg: {"name": LANG_NAMES.get(lg, lg).split(" (")[0]} for lg in langs},
        "pending": S.get("pending", []),
        "subs": {lg: parse_vtt(((d if i == 0 else d / lg) / "captions.vtt").read_text()) for i, lg in enumerate(langs)},
        "plugin": ENGINE_VERSION,  # the key keeps its old name: readers of lesson.js look for it
    }


def lessons_global(st):
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", st["lessons_global"]):
        raise SystemExit(f"lessons_global '{st['lessons_global']}' is not a JS name")
    return st["lessons_global"]


def encode_picture(src, dst, ss=None, dur=None, kbps=300):
    """Silent picture for slides: Dojo scenes are mostly still, so about 300 kbit/s keeps text sharp. Starts on a key frame."""
    cut = (["-ss", f"{ss:.3f}"] if ss else []) + ["-i", str(src)] + (["-t", f"{dur:.3f}"] if dur else [])
    sh(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *cut,
            "-map",
            "0:v:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-b:v",
            f"{kbps}k",
            "-maxrate",
            f"{round(kbps * 1.5)}k",
            "-bufsize",
            f"{kbps * 3}k",
            "-g",
            "60",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(dst),
        ]
    )


def encode_voice(src, i, dst, ss=None, dur=None):
    cut = (["-ss", f"{ss:.3f}"] if ss else []) + ["-i", str(src)] + (["-t", f"{dur:.3f}"] if dur else [])
    sh(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *cut,
            "-map",
            f"0:a:{i}",
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-ac",
            "1",
            "-movflags",
            "+faststart",
            str(dst),
        ]
    )


def check_sizes(files, limit=None):
    sizes = {f.name: f.stat().st_size for f in files}
    big = {k: v for k, v in sizes.items() if limit and v > limit}
    if big and limit:
        raise SystemExit(f"over the {limit // 1024 // 1024} MB per-file limit: {big}. Split the chapter or shorten it; nothing was published.")
    return sizes


def stream_md5(v, stream, ss=None, dur=None):
    """md5 of a stream (or of a time slice of it) copied out of video.mp4: it says whether the source of an encode changed, and costs no encode."""
    cut = (["-ss", f"{ss:.3f}"] if ss else []) + ["-i", str(v)] + (["-t", f"{dur:.3f}"] if dur else [])
    return sh(["ffmpeg", "-v", "error", *cut, "-map", stream, "-c", "copy", "-f", "md5", "-"]).stdout.strip()


def scene_keys(man, sid, langs):
    """The cache keys of the records that made a scene (picture, voice, dubs): None for a record that does not exist."""
    kinds = man["kinds"]
    keys = {k: (kinds.get(k, {}).get(sid) or {}).get("key") for k in ("render-soft", "render-burned", "narrate")}
    keys.update({lg: (kinds.get("dub", {}).get(f"{lg}/{sid}") or {}).get("key") for lg in langs[1:]})
    return keys


def chapter_inputs(v, man, T, langs, n, c):
    """The declared inputs of one chapter: its marks, the keys of its scenes, the encode settings, the tracks, and the md5 of every source slice."""
    dur = c["end"] - c["start"]
    members = [s["id"] for s in T["scenes"] if c["start"] - 1e-6 <= s["start"] < c["end"] - 1e-6]
    return {
        "chapter": {"n": n, "title": c["title"], "start": c["start"], "end": c["end"]},
        "scenes": {sid: scene_keys(man, sid, langs) for sid in members},
        "encode": CHAPTER_ENCODE,
        "langs": langs,
        "slice": {"picture": stream_md5(v, "0:v:0", c["start"], dur), **{lg: stream_md5(v, f"0:a:{i}", c["start"], dur) for i, lg in enumerate(langs)}},
    }


def drop_stale(p, keep, pattern):
    """Remove the player files that no chapter owns any more, by name; never the files a chapter keeps."""
    stale = sorted(f.name for f in p.iterdir() if re.fullmatch(pattern, f.name) and f.name not in keep)
    for name in stale:
        (p / name).unlink()
    return stale


def cmd_player(d, full=False):
    """Review copy: DIR/player/ with one picture file and one voice file per chapter (each under 15 MB) and an index.html that walks them.
    A chapter whose record is a valid hit and whose files are intact is kept; only stale files are removed."""
    d = Path(d)
    S = load(d)
    T = json.loads((d / "timing.json").read_text())
    p = d / "player"
    v = d / "video.mp4"
    p.mkdir(exist_ok=True)
    data = lesson_data(d, S, T)
    langs = list(data["voices"])
    segs, made, kept = [], [], []
    with lv_cache.Run(d, "chapter", [f"c{n}" for n in range(1, len(data["chapters"]) + 1)], full) as run:
        for n, c in enumerate(data["chapters"], 1):
            dur = c["end"] - c["start"]
            seg = {"start": c["start"], "end": c["end"], "picture": f"picture-c{n}.mp4", "voices": {lg: f"voice-{lg}-c{n}.mp4" for lg in langs}}
            inputs = chapter_inputs(v, run.man, T, langs, n, c)
            if run.lookup(f"c{n}", inputs) is not None:
                kept.append(n)
            else:
                encode_picture(v, p / seg["picture"], c["start"], dur)
                for i, lg in enumerate(langs):
                    encode_voice(v, i, p / seg["voices"][lg], c["start"], dur)  # .mp4, not .m4a: Artifacts do not serve .m4a
                run.store(f"c{n}", inputs, [f"player/{f}" for f in (seg["picture"], *seg["voices"].values())])
                made.append(n)
            segs.append(seg)
    owned = {seg["picture"] for seg in segs} | {f for seg in segs for f in seg["voices"].values()}
    stale = drop_stale(p, owned, r"(picture|voice-.+)-c\d+\.mp4")
    shutil.copy(d / "thumbnail.png", p / "poster.png")
    data["segments"] = segs
    data["poster"] = "poster.png"
    sizes = check_sizes(sorted(p.glob("*.mp4")), MB15)
    (p / "sizes.json").write_text(json.dumps({"per_file_bytes": sizes, "total_bytes": sum(sizes.values()), "limit_bytes": MB15}, indent=1))
    st = lv_theme.choose(d).settings
    (p / "index.html").write_text(player_page(data, st))  # single-writer: player page of this one player run
    one = player_page(inline_media(data, p), st)  # one file, nothing to fetch: opens in a sandboxed preview and from disk
    (p / "video.html").write_text(one)  # single-writer: player page of this one player run
    tot = sum(sizes.values()) / 1e6
    print(f"player: {len(made)} chapter(s) made {made}, {len(kept)} kept {kept}, {len(stale)} stale file(s) removed {stale}")
    print(
        f"{p}/index.html: {len(segs)} chapters, voices {', '.join(langs)}, {len(sizes)} files, largest {max(sizes.values()) / 1e6:.1f} MB, total {tot:.1f} MB"
        + ("  (over 64 MB: publish in several calls to the same Artifact url)" if tot > 64 else "")
    )
    print(f"{p}/video.html: the same player as one file, {len(one) / 1e6:.1f} MB, every medium inlined")


def player_page(data, st):
    h = (HERE / "design/player.html").read_text()
    for a_, b_ in {
        "TITLE": escape(data["title"]),
        "BRAND": escape(data["brand"]),
        "LESSON": json.dumps(data, ensure_ascii=False).replace("</", "<\\/"),
        "EXTRA": "",
        "STORAGE_KEY": json.dumps(st["storage_key"]).replace("<", "\\u003c"),
        "LESSONS_GLOBAL": lessons_global(st),
        **lv_theme.player_vars(st),
    }.items():
        h = h.replace("{{%s}}" % a_, b_)
    return h


def inline_media(data, p):
    """A copy of the lesson data whose picture, voice and poster names are data: URLs of the files in p."""

    def uri(name):
        mime = "image/png" if name.endswith(".png") else "video/mp4"
        return f"data:{mime};base64," + base64.b64encode((p / name).read_bytes()).decode()

    segs = [{**s, "picture": uri(s["picture"]), "voices": {lg: uri(f) for lg, f in s["voices"].items()}} for s in data["segments"]]
    return {**data, "segments": segs, "poster": uri(data["poster"])}


def copy_masters(d, ms, langs, pending):
    """The full output, so any later hosting can be built without re-rendering."""
    for f in MASTER_FILES:
        if (d / f).exists():
            shutil.copy(d / f, ms / f)
    for lg in langs[1:] + pending:
        if (d / lg).is_dir():
            (ms / lg).mkdir(exist_ok=True)
            for f in ("script.json", "captions.srt", "captions.vtt", "dub.json", "pending.txt"):
                if (d / lg / f).exists():
                    shutil.copy(d / lg / f, ms / lg / f)
    if (d / "player").is_dir():
        shutil.copytree(d / "player", ms / "player", dirs_exist_ok=True)


def cmd_package(d, media=None, full=False):
    """The lesson as READER files only (picture.mp4, voice-<lang>.m4a, lesson.js + lesson.json) in MEDIA/videos/<slug>/l<n>/; masters in MEDIA/video-masters/<slug>/l<n>/."""
    d = Path(d)
    S = load(d)
    T = json.loads((d / "timing.json").read_text())
    v = d / "video.mp4"
    L = S.get("lesson") or {}
    if not (L.get("slug") and L.get("n")):
        raise SystemExit('script.json needs "lesson": {"slug": "<NNN-slug>", "n": 1, "of": 3} to be packaged')
    data = lesson_data(d, S, T)
    langs = list(data["voices"])
    na = sum(1 for x in probe(str(v))["streams"] if x["codec_type"] == "audio")
    if na != len(langs):
        raise SystemExit(f"video.mp4 has {na} audio track(s) but script.json lists {langs}: run `lv.py tracks {d}` first")
    st = lv_theme.choose(d).settings
    media = media or (os.environ.get(st["media_env"]) if st["media_env"] else None) or os.environ.get("LV_MEDIA") or st["media_root"]
    if not media:
        raise SystemExit("package needs a media folder: pass it as the second argument, set LV_MEDIA, or set media_root in the theme settings")
    media = Path(os.path.expanduser(media))
    pk, ms = media / "videos" / L["slug"] / f"l{L['n']}", media / "video-masters" / L["slug"] / f"l{L['n']}"
    pk.mkdir(parents=True, exist_ok=True)
    ms.mkdir(parents=True, exist_ok=True)
    stale = drop_stale(pk, {f"voice-{lg}.m4a" for lg in langs}, r"voice-.+\.m4a")  # a language no longer listed; the rest is kept or replaced below
    made, kept = [], []
    with lv_cache.Run(d, "package", [str(pk / "picture.mp4")] + [str(pk / f"voice-{lg}.m4a") for lg in langs], full) as run:

        def reader_file(dst, stream, lg, encode, enc):
            inputs = {"file": str(dst), "source": stream_md5(v, stream), "encode": enc, "lang": lg}
            if run.lookup(str(dst), inputs) is not None:
                kept.append(dst.name)
                return
            encode(dst)
            run.store(str(dst), inputs, [str(dst)])
            made.append(dst.name)

        reader_file(pk / "picture.mp4", "0:v:0", "", lambda dst: encode_picture(v, dst), CHAPTER_ENCODE["picture"])
        for i, lg in enumerate(langs):
            reader_file(pk / f"voice-{lg}.m4a", f"0:a:{i}", lg, lambda dst, i=i: encode_voice(v, i, dst), CHAPTER_ENCODE["voice"])
            data["voices"][lg]["file"] = f"voice-{lg}.m4a"
    print(f"package: {len(made)} file(s) made {made}, {len(kept)} kept {kept}, {len(stale)} stale file(s) removed {stale}")
    data["picture"] = "picture.mp4"
    if (d / "thumbnail.png").exists():  # the player shows it before play; without it the first frame is a blank title card
        shutil.copy(d / "thumbnail.png", pk / "poster.png")
        data["poster"] = "poster.png"
    (pk / "lesson.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
    (pk / "lesson.js").write_text(
        "(window.{g}=window.{g}||{{}})[%s]=%s;\n".format(g=lessons_global(st)) % (json.dumps(data["id"]), json.dumps(data, ensure_ascii=True))
    )
    copy_masters(d, ms, langs, data["pending"])
    sizes = check_sizes(sorted(pk.iterdir()))
    print(
        f"package {pk}: "
        + ", ".join(f"{k} {v_ / 1e6:.1f} MB" for k, v_ in sizes.items())
        + f"; voices {', '.join(langs)}"
        + (f"; PENDING {', '.join(data['pending'])}" if data["pending"] else "")
        + f"\nmasters {ms}"
    )


# the phone profile: what an iPhone file preview plays (it runs no script). Measured on the 2026-12-10 pack: SSIM about 0.996 against
# the master at crf 36 veryslow. Not HEVC: bigger on this kind of video, and unsafe on Windows.
PHONE_ENCODE = {"picture": {"codec": "libx264", "profile": "high", "level": "4.0", "crf": 36, "tune": "animation", "preset": "veryslow"},
                "voice": {"codec": "aac", "kbps": 32, "ac": 1, "ar": 24000}}


def cmd_phone(d):
    """DIR/phone/: video.mp4 (H.264 High@4.0 + AAC of the first voice, faststart, no subtitle stream),
    voice-<lang>.m4a for every other voice, poster.jpg, lesson.json (chapters + subtitle cues). Nothing here needs a <track>."""
    d = Path(d)
    S = load(d)
    try:
        T = json.loads((d / "timing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"phone: cannot read {d / 'timing.json'}: {e}")
    v = d / "video.mp4"
    ph = d / "phone"
    ph.mkdir(exist_ok=True)
    data = lesson_data(d, S, T)
    langs = list(data["voices"])
    pe, ve = PHONE_ENCODE["picture"], PHONE_ENCODE["voice"]
    aac = ["-c:a", ve["codec"], "-b:a", f"{ve['kbps']}k", "-ac", str(ve["ac"]), "-ar", str(ve["ar"])]
    sh(["ffmpeg", "-y", "-v", "error", "-i", str(v), "-map", "0:v:0", "-map", "0:a:0", "-sn", "-dn", "-map_chapters", "-1",
        "-c:v", pe["codec"], "-profile:v", pe["profile"], "-level:v", pe["level"], "-crf", str(pe["crf"]), "-tune", pe["tune"],
        "-preset", pe["preset"], "-vf", "scale=-2:1080", "-pix_fmt", "yuv420p", *aac, "-movflags", "+faststart", str(ph / "video.mp4")])
    for i, lg in enumerate(langs[1:], 1):
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(v), "-map", f"0:a:{i}", "-vn", *aac, "-movflags", "+faststart", str(ph / f"voice-{lg}.m4a")])
    drop_stale(ph, {f"voice-{lg}.m4a" for lg in langs[1:]}, r"voice-.+\.m4a")
    sh(["ffmpeg", "-y", "-v", "error", "-i", str(d / "thumbnail.png"), "-vf", "scale=1280:-2", "-q:v", "4", str(ph / "poster.jpg")])
    (ph / "lesson.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))  # single-writer: one phone export run
    sizes = check_sizes(sorted(ph.iterdir()))
    print(f"phone {ph}: " + ", ".join(f"{k} {b / 1e6:.1f} MB" for k, b in sizes.items()) + f"; voices {', '.join(langs)}; {len(data['chapters'])} chapters")
