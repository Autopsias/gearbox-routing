"""Tests of the per-scene picture render (lv_render_seg). Named after the invariants they guard:

INV-1  a video made with reuse equals one made with --full from the same inputs (picture bytes, audio, captions, chapter marks).
INV-2  a change to any input of a scene makes that scene again; an unreadable input, a missing file or an unreadable record means make again.

The key tests need only the standard library (CI). The engine tests render a made-up 5-scene lesson through the real engine
(Chromium, ffmpeg) with the admission of the other engine tests, so they run on a developer machine only.
"""

import json
import math
import os
import re
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

import lv_cache
import lv_render_seg as seg
from lv_admission import VENV_PYTHON

HERE = Path(__file__).resolve().parent
FPS = 30
DEFAULT = [("a", 2.0, None), ("b", 2.5, "One"), ("c", 2.2, None), ("d", 2.7, "Two"), ("e", 2.1, None)]


def timing_of(spec, fps=FPS):
    """timing.json of a made-up lesson: spec = [(id, seconds, chapter or None)]."""
    t, scenes, chapters, caps = 0.0, [], [], []
    for sid, secs, chap in spec:
        scenes.append({"id": sid, "start": round(t, 3), "end": round(t + secs, 3), "cues": {"a": round(t + 0.5, 3)}, "sentences": [], "words": 3, "wpm": 130})
        caps.append({"start": round(t + 0.4, 3), "end": round(t + secs - 0.3, 3), "text": f"words of scene {sid}"})
        if chap:
            chapters.append({"title": chap, "start": round(t, 3)})
        t += secs
    return {"title": "T", "lang": "en", "chapters": chapters, "voice": "x", "duration": round(t, 3), "fps": fps, "scenes": scenes, "captions": caps}


def section(sid, text="Hello", extra=""):
    return (
        f'<section class="ds-scene" data-scene="{sid}">\n  <div class="ds-kicker" data-anim="fade">{sid}</div>\n'
        f'  <h2 class="ds-h2" data-anim="up" data-in="@a">{text} {sid}</h2>{extra}\n</section>\n'
    )


def page(sections, outside=""):
    return (
        '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="_ds/theme.css"></head><body>\n'
        + "".join(sections)
        + f'{outside}<script src="timing.js"></script><script>window.LV_BRAND=false</script><script src="_ds/runtime.js"></script></body></html>\n'
    )


def pic(sid):
    return '<div class="ds-frame"><img src="assets/pic.svg"></div>' if sid == "c" else ""


def write_files(d, spec, sections, captions="soft"):
    """The files render reads, for a lesson whose _ds folder exists: script, scenes, timing, a tone for the narration, captions."""
    T = timing_of(spec)
    d.mkdir(exist_ok=True)
    (d / "script.json").write_text(json.dumps({"title": "T", "lang": "en", "captions": captions, "thumbnail_at": 1, "scenes": []}))
    (d / "scenes.html").write_text(page(sections))
    (d / "claims.json").write_text(json.dumps({"claims": []}))  # no numbers on screen or said: the fact-check gate passes empty
    (d / "timing.json").write_text(json.dumps(T))
    (d / "timing.js").write_text("window.TIMING=" + json.dumps(T) + ";")
    n = int(T["duration"] * 24000)
    with wave.open(str(d / "narration.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 220 * i / 24000))) for i in range(n)))

    def ts(x):
        return f"{int(x // 3600):02d}:{int(x % 3600 // 60):02d}:{x % 60:06.3f}".replace(".", ",")

    (d / "captions.srt").write_text("\n".join(f"{i + 1}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n" for i, c in enumerate(T["captions"])))
    return T


def fake_ds(d):
    """A small stand-in for the _ds folder, enough for the key tests (the engine tests use the real one made by lv.py init)."""
    (d / "_ds" / "fonts").mkdir(parents=True, exist_ok=True)
    (d / "_ds" / "theme.css").write_text(":root{--accent:#2563eb}")
    (d / "_ds" / "runtime.js").write_text("// runtime")


def keys(d, burn=False):
    T = json.loads((d / "timing.json").read_text())
    ids, _, inputs = seg.lesson_inputs(d, T, T["fps"], burn)
    return {sid: lv_cache.scene_key(seg.kind_of(burn), inputs[sid], "fp") for sid in ids}


@pytest.fixture(autouse=True)
def fixed_toolchain(monkeypatch):
    monkeypatch.setattr(lv_cache, "engine_version", lambda kind: "e1")
    monkeypatch.setattr(lv_cache, "toolchain", lambda kind: {"t": 1})


def unit_lesson(tmp_path, spec=DEFAULT, name="l"):
    d = tmp_path / name
    d.mkdir()
    fake_ds(d)
    (d / "assets").mkdir()
    (d / "assets" / "pic.svg").write_text("<svg/>")
    write_files(d, spec, [section(sid, extra='<img src="assets/pic.svg">' if sid == "c" else "") for sid, _, _ in spec])
    return d


def changed(before, after):
    return sorted(s for s in after if before.get(s) != after[s])


# ---- the key (INV-2) --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("burn", [False, True])
def test_inv2_the_key_inputs_are_exactly_the_declared_list(tmp_path, burn):
    d = unit_lesson(tmp_path)
    T = json.loads((d / "timing.json").read_text())
    _, _, inputs = seg.lesson_inputs(d, T, FPS, burn)
    assert all(sorted(v) == sorted(lv_cache.KINDS[seg.kind_of(burn)]) for v in inputs.values())


def test_inv2_every_declared_input_reaches_the_key(tmp_path):
    """One planted change per declared input; the scenes that miss are exactly the ones the change belongs to."""
    base = keys(unit_lesson(tmp_path))
    burned = keys(tmp_path / "l", True)
    html = (tmp_path / "l" / "scenes.html").read_text()

    def edit(fn):
        d = tmp_path / "x"
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(tmp_path / "l", d)
        fn(d)
        return d

    def timing(fn):
        def go(d):
            T = json.loads((d / "timing.json").read_text())
            fn(T)
            (d / "timing.json").write_text(json.dumps(T))

        return go

    every = ["a", "b", "c", "d", "e"]
    cases = {
        "section": (lambda d: (d / "scenes.html").write_text(html.replace("Hello b", "Other b")), ["b"]),
        "timing cue": (timing(lambda T: T["scenes"][1]["cues"].update(a=T["scenes"][1]["start"] + 0.9)), ["b"]),
        "timing length": (timing(lambda T: T["scenes"][2].update(end=T["scenes"][2]["end"] + 0.1)), ["c"]),
        "asset": (lambda d: (d / "assets" / "pic.svg").write_text("<svg x='1'/>"), ["c"]),
        "asset missing": (lambda d: (d / "assets" / "pic.svg").unlink(), ["c"]),
        "ds theme": (lambda d: (d / "_ds" / "theme.css").write_text(":root{--accent:#000}"), every),
        "ds font": (lambda d: (d / "_ds" / "fonts" / "f.ttf").write_text("x"), every),
        "outside": (lambda d: (d / "scenes.html").write_text(html.replace("window.LV_BRAND=false", "window.LV_BRAND='x'")), every),
        "fps": (timing(lambda T: T.update(fps=24)), every),
    }
    for name, (fn, want) in cases.items():
        d = edit(fn)
        after = keys(d)
        assert (changed(base, after) == want) or (name == "fps" and changed(base, after) == every), (name, changed(base, after))
        assert changed(burned, keys(d, True)), name
    # captions: only the burned kind has them
    d = edit(timing(lambda T: T["captions"][2].update(text="other words")))
    assert changed(base, keys(d)) == [] and changed(burned, keys(d, True)) == ["c"]
    # the burn flag itself: the two kinds never share a key
    assert set(base.values()).isdisjoint(burned.values())


def test_inv2_a_move_by_part_of_a_frame_misses_and_a_move_by_whole_frames_can_hit(tmp_path):
    d = unit_lesson(tmp_path)
    base = keys(d)
    # 0.05 s inserted before scene b at 30 fps: every later scene starts 1.5 frames later, same length and frame count class
    shifted = [("a", 2.05, None)] + DEFAULT[1:]
    d2 = unit_lesson(tmp_path, shifted, "s")
    got = changed(base, keys(d2))
    assert got == ["a", "b", "c", "d", "e"]
    # the sample times alone: two timings, same frame count and every other input equal
    d3 = unit_lesson(tmp_path, [("a", 2.0 + 0.4 / FPS, None)] + DEFAULT[1:], "p")
    T0, T1 = (json.loads((x / "timing.json").read_text()) for x in (d, d3))
    s0 = seg.lesson_inputs(d, T0, FPS, False)[2]["b"]
    s1 = seg.lesson_inputs(d3, T1, FPS, False)[2]["b"]
    assert s0["frames"]["count"] == s1["frames"]["count"] and s0["frames"]["sample0"] != s1["frames"]["sample0"]
    assert {k: v for k, v in s0.items() if k != "frames"} == {k: v for k, v in s1.items() if k != "frames"}
    assert lv_cache.scene_key("render-soft", s0, "fp") != lv_cache.scene_key("render-soft", s1, "fp")
    # whole frames (1 s = 30 frames): the later scenes keep their key
    d4 = unit_lesson(tmp_path, [("a", 3.0, None)] + DEFAULT[1:], "w")
    assert changed(base, keys(d4)) == ["a"]
    # one scene 1 frame longer (narrate pads every scene to whole frames; timing.json rounds to ms): the later scenes start 1 frame later on
    # a start that is a whole frame within the rounding, so only the edited scene misses (the fault: every later scene missed)
    d5 = unit_lesson(tmp_path, [("a", 2.0, None), ("b", 2.5 + 1 / FPS, "One")] + DEFAULT[2:], "f1")
    assert changed(base, keys(d5)) == ["b"]


def test_inv2_scene_order_added_removed_and_moved_scenes_at_key_level(tmp_path):
    base = keys(unit_lesson(tmp_path))
    n = ("n", 2.0, None)
    # added at the end of the lesson: only the new scene is new; the kept scenes hit except the one that is no longer last
    after = keys(unit_lesson(tmp_path, DEFAULT + [n], "add2"))
    assert all(after[s] == base[s] for s in base if s != "e") and "n" in after  # e is no longer the last scene: its key changes
    assert after["e"] != base["e"]
    # removed: scenes after the removed one start earlier by a whole number of frames, so their keys hold except those whose start moved by a part of a frame
    removed = keys(unit_lesson(tmp_path, [x for x in DEFAULT if x[0] != "c"], "rm"))
    assert removed["a"] == base["a"] and removed["b"] == base["b"]
    assert "c" not in removed
    # swap of two middle scenes of unequal length with a chapter on one of them: with the bar drawn after the join no scene input changed
    # (a scene starting on a whole frame looks the same wherever it starts), so every piece hits and only the join order changes
    sw = keys(unit_lesson(tmp_path, [DEFAULT[0], DEFAULT[2], DEFAULT[1], DEFAULT[3], DEFAULT[4]], "swap"))
    assert changed(base, sw) == []


def test_a_scene_with_no_frame_on_the_grid_stops_render_and_names_it():
    T = timing_of([("a", 2.0, None), ("tiny", 0.01, None), ("z", 2.0, None)])
    T["scenes"][1].update(start=2.01, end=2.02)
    T["scenes"][2].update(start=2.02, end=4.02)
    with pytest.raises(SystemExit) as e:
        seg.frame_bounds(T, FPS)
    assert "tiny" in str(e.value)


def test_split_scenes_keeps_the_outer_html_and_the_rest(tmp_path):
    html = page([section("a"), section("b")], outside="<p>x</p>")
    sections, outside = seg.split_scenes(html)
    assert list(sections) == ["a", "b"] and sections["a"].startswith("<section") and sections["a"].endswith("</section>")
    assert "data-scene" not in outside and "<p>x</p>" in outside


def test_inv2_an_unreadable_asset_never_gives_the_same_key_twice(tmp_path):
    d = unit_lesson(tmp_path)
    (d / "assets" / "pic.svg").chmod(0)
    try:
        if os.access(d / "assets" / "pic.svg", os.R_OK):
            pytest.skip("this user can read a mode 0 file")
        assert keys(d)["c"] != keys(d)["c"]
    finally:
        (d / "assets" / "pic.svg").chmod(0o644)


def test_inv2_a_record_for_a_piece_is_a_miss_when_its_file_is_edited(tmp_path):
    d = unit_lesson(tmp_path)
    T = json.loads((d / "timing.json").read_text())
    inputs = seg.lesson_inputs(d, T, FPS, False)[2]["a"]
    rel = ".lvcache/render-soft/a.mp4"
    (d / ".lvcache" / "render-soft").mkdir(parents=True)
    (d / rel).write_bytes(b"piece")
    with lv_cache.Run(d, "render-soft", ["a"]) as run:
        run.store("a", inputs, [rel], {"times": [0.0], "png": ["x"], "count": 1})
    with lv_cache.Run(d, "render-soft", ["a"]) as run:
        assert run.lookup("a", inputs) is not None
        assert run.lookup("a", {**inputs, "burn": True}) is None
    (d / rel).write_bytes(b"edited")
    with lv_cache.Run(d, "render-soft", ["a"]) as run:
        assert run.lookup("a", inputs) is None


# ---- the engine (developer machine) ----------------------------------------------------------------------------------------------


def run_lv(admission, d, *args):
    proc = admission.run([str(VENV_PYTHON), str(HERE / "lv.py"), args[0], str(d), *args[1:]])
    assert proc.returncode == 0, f"{args}\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    return proc.stdout


def counts(out):
    return {k: (int(a), int(b)) for k, a, b in re.findall(r"(render-\w+): (\d+) scene\(s\) captured, (\d+) kept", out)}


def probe(path, *what):
    return json.loads(subprocess.run(["ffprobe", "-v", "error", *what, "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)


def outputs(d):
    """What INV-1 compares between a reuse run and a --full run."""
    o = {}
    for name in ("video.mp4",):
        o[name + ":video"] = subprocess.run(["ffmpeg", "-v", "error", "-i", str(d / name), "-map", "0:v", "-c", "copy", "-f", "h264", "-"], capture_output=True, check=True).stdout
        o[name + ":chapters"] = json.dumps(probe(d / name, "-show_chapters")["chapters"], sort_keys=True)
    v = d / "video.mp4"
    o["subtitles"] = subprocess.run(["ffmpeg", "-v", "error", "-i", str(v), "-map", "0:s", "-f", "srt", "-"], capture_output=True, check=True).stdout
    o["audio_pts"] = probe(v, "-select_streams", "a:0", "-show_entries", "packet=pts_time", "-read_intervals", "%+#1")["packets"][0]["pts_time"]
    o["audio"] = subprocess.run(["ffmpeg", "-v", "error", "-i", str(v), "-map", "0:a:0", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return o


@pytest.fixture(scope="module")
def base(admission, tmp_path_factory):
    """A made-up lesson rendered once (soft subtitles); each test works on a copy."""
    d = tmp_path_factory.mktemp("rl") / "lesson"
    d.mkdir()
    run_lv(admission, d, "init")
    spec = DEFAULT
    (d / "assets").mkdir()
    (d / "assets" / "pic.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><rect width="400" height="300" fill="#2563eb"/></svg>')
    write_files(d, spec, [section(sid, extra=pic(sid)) for sid, _, _ in spec])
    out = run_lv(admission, d, "render")
    assert counts(out) == {"render-soft": (5, 0)}, out
    return d


@pytest.fixture
def lesson(base, tmp_path):
    d = tmp_path / "lesson"
    shutil.copytree(base, d)
    return d


def rewrite(d, spec, texts=None):
    """Write the made-up lesson again for a changed spec (the _ds folder and assets stay)."""
    write_files(d, spec, [section(sid, extra=pic(sid), **(texts or {}).get(sid, {})) for sid, _, _ in spec])


def reuse_equals_full(admission, d, expect):
    """Render with reuse, check what it captured, then render --full in the same folder: every compared output must be equal."""
    out = run_lv(admission, d, "render")
    assert counts(out) == expect, out
    a = outputs(d)
    run_lv(admission, d, "render", "--full")
    b = outputs(d)
    for k in a:
        if k == "audio":
            assert len(a[k]) == len(b[k]) and max(abs(x - y) for x, y in zip(a[k][::2], b[k][::2])) <= 1, k
        else:
            assert a[k] == b[k], k


def test_inv2_planted_changes_on_the_engine(admission, lesson):
    first = run_lv(admission, lesson, "render")
    assert counts(first) == {"render-soft": (0, 5)}, first  # a second run hits for both kinds
    # a text change in scene b leaves a and c.. as hits
    rewrite(lesson, DEFAULT, texts={"b": {"text": "Changed"}})
    assert counts(run_lv(admission, lesson, "render")) == {"render-soft": (1, 4)}
    # an image changed: only its scene
    (lesson / "assets" / "pic.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><rect width="400" height="300" fill="#b91c1c"/></svg>')
    assert counts(run_lv(admission, lesson, "render")) == {"render-soft": (1, 4)}
    # an edited segment file is a miss
    (lesson / ".lvcache" / "render-soft" / "d.mp4").write_bytes(b"edited")
    assert counts(run_lv(admission, lesson, "render")) == {"render-soft": (1, 4)}
    # a token changed in _ds/theme.css makes every scene a miss
    css = lesson / "_ds" / "theme.css"
    css.write_text(css.read_text().replace("--accent:#2563eb", "--accent:#15803d", 1))
    assert counts(run_lv(admission, lesson, "render")) == {"render-soft": (5, 0)}


@pytest.mark.parametrize(
    "name,spec,expect",
    [
        ("insert 0.05 s before a kept scene", [("a", 2.05, None)] + DEFAULT[1:], (5, 0)),
        ("scene added at the end", DEFAULT + [("n", 2.0, None)], (2, 4)),
        ("scene removed", [x for x in DEFAULT if x[0] != "c"], (0, 4)),
        ("swap of two middle scenes", [DEFAULT[0], DEFAULT[2], DEFAULT[1], DEFAULT[3], DEFAULT[4]], (0, 5)),
    ],
)
def test_inv2_scene_order_output_equals_a_full_run(admission, lesson, name, spec, expect):
    rewrite(lesson, spec)
    out = run_lv(admission, lesson, "render")
    got = counts(out)["render-soft"]
    assert got == expect, (name, out)
    a = outputs(lesson)
    run_lv(admission, lesson, "render", "--full")
    b = outputs(lesson)
    assert a["video.mp4:video"] == b["video.mp4:video"]
    assert a["subtitles"] == b["subtitles"] and a["video.mp4:chapters"] == b["video.mp4:chapters"]


def test_inv1_a_reuse_run_and_a_full_run_give_the_same_video_audio_captions_and_chapters(admission, lesson):
    spec = [("a", 2.0, None), ("b", 3.1, "One"), ("c", 2.2, None), ("d", 2.7, "Two"), ("e", 2.1, None)]  # b is longer
    rewrite(lesson, spec)
    reuse_equals_full(admission, lesson, {"render-soft": (1, 4)})
    # b is 0.6 s = 18 whole frames longer: the scenes after it start whole frames later and keep their pieces


def test_stale_scene_check_known_positive_and_the_floor(admission, lesson):
    """A kept scene whose source changed without a new record: qa's picture check fails and names the scene; an untouched one passes."""
    code = "import sys, json; sys.path.insert(0, sys.argv[1]); import lv_render_seg as s; T = json.load(open(sys.argv[2] + '/timing.json')); print('ROW', json.dumps(s.stale_check(sys.argv[2], T, 7)))"

    def row():
        p = admission.run([str(VENV_PYTHON), "-c", code, str(HERE), str(lesson)])
        assert p.returncode == 0, p.stderr[-1500:]
        return json.loads(next(x for x in p.stdout.splitlines() if x.startswith("ROW "))[4:])

    run_lv(admission, lesson, "render")  # all hits: 5 kept scenes, 3 are checked
    level, detail = row()
    assert level == "PASS" and "3 kept scene" in detail, detail
    html = (lesson / "scenes.html").read_text()
    (lesson / "scenes.html").write_text(html.replace('<h2 class="ds-h2" data-anim="up" data-in="@a">Hello', '<h2 class="ds-h2" style="color:#b91c1c" data-anim="up" data-in="@a">Hello'))
    level, detail = row()
    assert level == "FAIL" and "run lv.py render" in detail and "--full" in detail and re.search(r"scene [a-e]", detail), detail


def test_stale_scene_check_passes_after_a_length_edit_moved_the_kept_scenes(admission, lesson):
    """A longer scene shifts the kept scenes later in the page: the check recaptures them at their new place and passes (record times are relative to the scene start)."""
    code = "import sys, json; sys.path.insert(0, sys.argv[1]); import lv_render_seg as s; T = json.load(open(sys.argv[2] + '/timing.json')); print('ROW', json.dumps(s.stale_check(sys.argv[2], T, 7)))"
    run_lv(admission, lesson, "render")
    rewrite(lesson, [("a", 2.0, None), ("b", 3.1, "One"), ("c", 2.2, None), ("d", 2.7, "Two"), ("e", 2.1, None)])
    run_lv(admission, lesson, "render")
    p = admission.run([str(VENV_PYTHON), "-c", code, str(HERE), str(lesson)])
    row = json.loads(next(x for x in p.stdout.splitlines() if x.startswith("ROW "))[4:])
    assert row[0] == "PASS", row


def test_stale_scene_fewer_than_three_hits(admission, lesson):
    """A run that kept only 1 or 2 scenes checks each of them."""
    rewrite(lesson, DEFAULT, texts={x: {"text": "New"} for x in "bcd"})
    out = run_lv(admission, lesson, "render")
    assert counts(out)["render-soft"] == (3, 2)
    code = "import sys, json; sys.path.insert(0, sys.argv[1]); import lv_render_seg as s; T = json.load(open(sys.argv[2] + '/timing.json')); print('ROW', json.dumps(s.stale_check(sys.argv[2], T, 1)))"
    p = admission.run([str(VENV_PYTHON), "-c", code, str(HERE), str(lesson)])
    row = json.loads(next(x for x in p.stdout.splitlines() if x.startswith("ROW "))[4:])
    assert row[0] == "PASS" and row[1].startswith("2 kept scene"), row


def test_render_with_a_relative_lesson_folder(admission, lesson):
    """lv.py render . from inside the lesson folder: the join list must not depend on the folder being given as an absolute path."""
    proc = admission.run([str(VENV_PYTHON), str(HERE / "lv.py"), "render", "."], cwd=lesson)
    assert proc.returncode == 0, f"{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    assert counts(proc.stdout) == {"render-soft": (0, 5)}
