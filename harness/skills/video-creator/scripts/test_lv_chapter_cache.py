"""Tests of the per-chapter cache of player and package (kind "chapter" and "package"). Named after the invariants they guard:

INV-1  a video made with reuse equals one made with --full from the same inputs (video stream, audio, captions, chapter marks, player page).
INV-2  a change to any declared input makes the chapter (or file) again; a missing file or an edited file means make again.

The unit tests need only the standard library (CI, empty HOME, no ffmpeg or Chromium: the encoders are replaced). The end-to-end test
drives the real engine on the sample lesson (Kokoro, Chromium, ffmpeg). It is a developer-machine test and long, so it runs only with
LV_E2E_INV1=1 (and skips without the engine venv).
"""

import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

import lv_cache
import lv_package

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "lesson"
CH = {"chapter": {"n": 1, "title": "A", "start": 0.0, "end": 5.0}, "scenes": {"s1": {"narrate": "k1"}}, "encode": {"picture": 1}, "langs": ["en"], "slice": {"picture": "m"}}


@pytest.fixture(autouse=True)
def fixed_toolchain(monkeypatch):
    monkeypatch.setattr(lv_cache, "engine_version", lambda kind: "e1")
    monkeypatch.setattr(lv_cache, "toolchain", lambda kind: {"t": 1})


# ---- INV-2 for kind chapter (and package) ------------------------------------------------------------------------------------------


def changed_input(name):
    c = json.loads(json.dumps(CH))
    return {
        "chapter": lambda: c["chapter"].update(end=6.0),
        "scenes": lambda: c["scenes"]["s1"].update(narrate="k2"),
        "encode": lambda: c["encode"].update(picture=2),
        "langs": lambda: c.update(langs=["en", "es"]),
        "slice": lambda: c["slice"].update(picture="other"),
    }[name]() or c


@pytest.mark.parametrize("name", sorted(lv_cache.KINDS["chapter"]))
def test_inv2_every_declared_chapter_input_reaches_the_key(name):
    assert lv_cache.scene_key("chapter", changed_input(name)) != lv_cache.scene_key("chapter", CH)


def test_inv2_chapter_and_package_inputs_are_exactly_the_declared_list():
    for kind, inputs in (("chapter", CH), ("package", {"file": "f", "source": "s", "encode": {}, "lang": "en"})):
        lv_cache.scene_key(kind, inputs)
        with pytest.raises(ValueError):
            lv_cache.scene_key(kind, {k: v for k, v in list(inputs.items())[1:]})
        with pytest.raises(ValueError):
            lv_cache.scene_key(kind, {**inputs, "extra": 1})


def lesson_with_two_chapters(tmp_path, monkeypatch):
    """A made-up lesson folder for cmd_player: the encoders write a marker file, the slice md5 is the scene keys' stand-in."""
    d = tmp_path / "l"
    shutil.copytree(FIXTURE, d)
    S = json.loads((d / "script.json").read_text())
    T = {"title": "T", "chapters": [{"title": "Start", "start": 0.0}, {"title": "Finish", "start": 6.0}], "duration": 9.0, "fps": 30,
         "scenes": [{"id": "a1", "start": 0.0, "end": 3.0}, {"id": "a2", "start": 3.0, "end": 6.0}, {"id": "a3", "start": 6.0, "end": 9.0}]}
    (d / "timing.json").write_text(json.dumps(T))
    for lg in ("en", "es"):
        (d / ("" if lg == "en" else lg)).mkdir(exist_ok=True)
        (d / ("" if lg == "en" else lg) / "captions.vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi\n")
    (d / "thumbnail.png").write_bytes(b"png")
    (d / "video.mp4").write_bytes(b"v")
    S["dubs"] = ["es"]
    (d / "script.json").write_text(json.dumps(S))
    calls = []
    marker = {"v": "x"}
    monkeypatch.setattr(lv_package, "stream_md5", lambda v, stream, ss=None, dur=None: f"{marker['v']}{stream}{ss}")
    monkeypatch.setattr(lv_package, "encode_picture", lambda src, dst, ss=None, dur=None, kbps=300: (Path(dst).write_bytes(b"pic"), calls.append(Path(dst).name)))
    monkeypatch.setattr(lv_package, "encode_voice", lambda src, i, dst, ss=None, dur=None: (Path(dst).write_bytes(b"voi"), calls.append(Path(dst).name)))
    return d, calls, marker


def test_player_keeps_unchanged_chapters_and_makes_only_the_changed_one(tmp_path, monkeypatch, capsys):
    d, calls, marker = lesson_with_two_chapters(tmp_path, monkeypatch)
    lv_package.cmd_player(d)
    assert "2 chapter(s) made [1, 2], 0 kept []" in capsys.readouterr().out
    calls.clear()
    lv_package.cmd_player(d)
    assert calls == [] and "0 chapter(s) made [], 2 kept [1, 2]" in capsys.readouterr().out
    # the source of chapter 2 only changes (the slice hash starts at 6.0): chapter 1 is not touched
    monkeypatch.setattr(lv_package, "stream_md5", lambda v, stream, ss=None, dur=None: f"{'new' if ss == 6.0 else 'x'}{stream}{ss}")
    kept_file = d / "player" / "picture-c1.mp4"
    before = kept_file.stat().st_mtime_ns
    lv_package.cmd_player(d)
    assert sorted(calls) == ["picture-c2.mp4", "voice-en-c2.mp4", "voice-es-c2.mp4"] and kept_file.stat().st_mtime_ns == before
    assert "1 chapter(s) made [2], 1 kept [1]" in capsys.readouterr().out
    # --full makes both again
    calls.clear()
    lv_package.cmd_player(d, full=True)
    assert len(calls) == 6


def test_player_edited_kept_file_is_made_again_and_a_stale_file_is_removed_by_name(tmp_path, monkeypatch, capsys):
    d, calls, _ = lesson_with_two_chapters(tmp_path, monkeypatch)
    lv_package.cmd_player(d)
    p = d / "player"
    (p / "voice-fr-c1.mp4").write_bytes(b"old language")  # no chapter owns it
    (p / "picture-c9.mp4").write_bytes(b"old chapter")
    (p / "notes.txt").write_text("mine")  # not a chapter file: never touched
    (p / "voice-es-c2.mp4").write_bytes(b"edited")  # a kept chapter whose file was edited
    keep = (p / "picture-c1.mp4").stat().st_mtime_ns
    calls.clear()
    capsys.readouterr()
    lv_package.cmd_player(d)
    out = capsys.readouterr().out
    assert not (p / "voice-fr-c1.mp4").exists() and not (p / "picture-c9.mp4").exists()
    assert (p / "notes.txt").read_text() == "mine" and (p / "picture-c1.mp4").stat().st_mtime_ns == keep
    assert "2 stale file(s) removed ['picture-c9.mp4', 'voice-fr-c1.mp4']" in out
    assert "1 chapter(s) made [2], 1 kept [1]" in out and (p / "voice-es-c2.mp4").read_bytes() == b"voi"


def test_package_keeps_a_valid_hit_and_copies_the_rest(tmp_path, monkeypatch, capsys):
    d, calls, marker = lesson_with_two_chapters(tmp_path, monkeypatch)
    monkeypatch.setattr(lv_package, "probe", lambda f: {"streams": [{"codec_type": "audio"}, {"codec_type": "audio"}]})
    media = tmp_path / "media"
    lv_package.cmd_package(d, str(media))
    assert "3 file(s) made" in capsys.readouterr().out
    pk = media / "videos" / "900-parity-test" / "l1"
    (pk / "voice-fr.m4a").write_bytes(b"gone language")
    calls.clear()
    lv_package.cmd_package(d, str(media))
    out = capsys.readouterr().out
    assert calls == [] and "0 file(s) made [], 3 kept" in out and not (pk / "voice-fr.m4a").exists()
    (pk / "voice-es.m4a").write_bytes(b"edited")  # the record's hash no longer matches the file
    lv_package.cmd_package(d, str(media))
    assert calls == ["voice-es.m4a"] and (pk / "voice-es.m4a").read_bytes() == b"voi"
    calls.clear()
    lv_package.cmd_package(d, str(media), full=True)
    assert len(calls) == 3


# ---- INV-1 end to end (developer machine) ----------------------------------------------------------------------------------------

E2E = os.environ.get("LV_E2E_INV1") == "1"


def e2e_helpers():
    import test_lv_render_cache as rc  # run_lv, outputs, probe: the same comparison INV-1 uses for the render step

    return rc


def ids_of(out, label):
    """(made, reused) scene ids a step printed beside its counts."""
    m = re.search(rf"{label} made \[([^\]]*)\], reused \[([^\]]*)\]", out)
    assert m, f"{label}: no id line in\n{out[-1500:]}"
    return [[x.strip(" '") for x in g.split(",") if x.strip()] for g in m.groups()]


def run_fix(rc, admission, d, media, *, full, voice_from=None):
    """The fix loop on a lesson folder: narrate, dub es, render, player, package. Returns the stdout of every step.
    The Spanish voice is random from one run to the next (s02), so it is not part of INV-1: the --full copy takes the Spanish dub of the reuse copy."""
    fl = ["--full"] if full else []
    out = {"narrate": rc.run_lv(admission, d, "narrate", *fl)}
    if voice_from:
        shutil.copytree(voice_from / "es", d / "es", dirs_exist_ok=True)
    else:
        out["dub"] = rc.run_lv(admission, d, "dub", "es")
    for s in (("render",), ("player",), ("package", str(media))):
        out[s[0]] = rc.run_lv(admission, d, *s, *fl)
    return out


def ffmpeg_out(*args):
    return subprocess.run(["ffmpeg", "-v", "error", *args], capture_output=True, check=True).stdout


def outputs(rc, d):
    """What INV-1 compares: video stream bytes, chapter marks, every subtitle track, every decoded audio track (both files, all tracks)."""
    o = {}
    for name in ("video.mp4",):
        o[name + ":video"] = ffmpeg_out("-i", str(d / name), "-map", "0:v", "-c", "copy", "-f", "h264", "-")
        o[name + ":chapters"] = json.dumps(rc.probe(d / name, "-show_chapters")["chapters"], sort_keys=True)
    streams = rc.probe(d / "video.mp4", "-show_entries", "stream=codec_type")["streams"]
    for kind, key in (("audio", "a"), ("subtitle", "s")):
        for i in range(sum(1 for s in streams if s["codec_type"] == kind)):
            o[f"{key}{i}"] = ffmpeg_out("-i", str(d / "video.mp4"), "-map", f"0:{key}:{i}", *(["-f", "s16le"] if key == "a" else ["-f", "srt"]), "-")
    return o


# The English voice is exactly reproducible; the Spanish voice is random (s02 floor: 1.5 to 1.8 steps on the decoded audio), so its tracks get 8 steps.
SPANISH_FLOOR = 8


def compare(rc, a, b):
    oa, ob = outputs(rc, a), outputs(rc, b)
    assert oa.keys() == ob.keys()
    for k in oa:
        if re.fullmatch(r"a\d", k):
            sa, sb = struct.unpack(f"<{len(oa[k]) // 2}h", oa[k]), struct.unpack(f"<{len(ob[k]) // 2}h", ob[k])
            assert len(sa) == len(sb) and max(abs(x - y) for x, y in zip(sa, sb)) <= (1 if k == "a0" else SPANISH_FLOOR), k
        else:
            assert oa[k] == ob[k], k
    assert (a / "player" / "index.html").read_text() == (b / "player" / "index.html").read_text()


@pytest.fixture(scope="module")
def finished(admission, tmp_path_factory):
    """The sample lesson after a first full run of the fix loop: the start state of every fix below."""
    if not E2E:
        pytest.skip("end-to-end INV-1 runs with LV_E2E_INV1=1 (developer machine, several minutes)")
    rc = e2e_helpers()
    root = tmp_path_factory.mktemp("inv1")
    d = root / "lesson"
    shutil.copytree(FIXTURE, d)
    rc.run_lv(admission, d, "init")
    run_fix(rc, admission, d, root / "media", full=True)
    return rc, root, d


def fixed_pair(finished, edit, tag):
    """Two copies of the finished lesson with the same edit: one gets the reuse run, one the --full run."""
    rc, root, d = finished
    pair = {}
    for name in ("reuse", "full"):
        pair[name] = root / f"{tag}-{name}"
        shutil.copytree(d, pair[name], symlinks=True)
        edit(pair[name])
    return rc, root, pair


def edit_narration(d):
    s = json.loads((d / "script.json").read_text())
    s["scenes"][1]["narration"] += " And one more sentence that makes this scene longer."
    (d / "script.json").write_text(json.dumps(s, indent=2))


def edit_content_only(d):
    html = (d / "scenes.html").read_text()
    sid = '"a2"'
    assert sid in html or "a2" in html
    (d / "scenes.html").write_text(re.sub(r"(data-scene=\"a2\"[^>]*>)", r"\1<p class=\"ds-lead\">on-screen edit only</p>", html, count=1))


def test_inv1_a_length_changing_edit_with_reuse_equals_full(admission, finished):
    rc, root, pair = fixed_pair(finished, edit_narration, "len")
    out = run_fix(rc, admission, pair["reuse"], root / "media-reuse", full=False)
    run_fix(rc, admission, pair["full"], root / "media-full", full=True, voice_from=pair["reuse"])
    made, reused = ids_of(out["narrate"], "narrate")
    print("narrate made", made, "reused", reused)
    assert "a2" in made and "a1" in reused
    rmade, rreused = ids_of(out["render"], "render-soft")
    print("render-soft made", rmade, "reused", rreused)
    # s06 pads every scene to whole frames, so a longer a2 moves a3 by whole frames and a3 keeps its piece: only a2 is captured
    assert rmade == ["a2"] and sorted(rreused) == ["a1", "a3"]
    print(out["player"], out["package"])
    compare(rc, pair["reuse"], pair["full"])
    again(rc, admission, pair["reuse"], root / "media-reuse")


def again(rc, admission, d, media):
    """player and package run a second time on unchanged input: every chapter and every file is kept (the record is a valid hit on real data)."""
    assert "0 chapter(s) made [], 2 kept [1, 2]" in rc.run_lv(admission, d, "player")
    assert "0 file(s) made [], 3 kept" in rc.run_lv(admission, d, "package", str(media))


def test_inv1_a_content_only_edit_keeps_the_other_scenes_and_equals_full(admission, finished):
    rc, root, pair = fixed_pair(finished, edit_content_only, "content")
    out = run_fix(rc, admission, pair["reuse"], root / "media-reuse2", full=False)
    run_fix(rc, admission, pair["full"], root / "media-full2", full=True, voice_from=pair["reuse"])
    rmade, rreused = ids_of(out["render"], "render-soft")
    print("render-soft made", rmade, "reused", rreused)
    assert rmade == ["a2"] and "a1" in rreused and "a3" in rreused
    print(out["player"], out["package"])
    compare(rc, pair["reuse"], pair["full"])
    again(rc, admission, pair["reuse"], root / "media-reuse2")
