"""Tests that drive the real engine (Chromium, ffmpeg, Kokoro, Whisper) through ~/.cache/video-creator/venv on the sample lesson.

They are a video job: each step waits for the machine like a lvlock.sh heavy step and runs under govrun (see lv_admission.py).
A step that cannot get in before the deadline fails with a line that names the wait; a run whose only failures are such waits exits 75 (undecided), see conftest.py. Without the venv the whole file skips (CI).
Output is checked against golden files of the old engine (fixtures/golden): English voice, timing and captions must not change.
"""

import hashlib
import json
import math
import random
import struct
import subprocess
import wave
from pathlib import Path

import pytest

import lv_admission
from lv_admission import VENV_PYTHON

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "fixtures" / "golden"


def ok(proc):
    assert proc.returncode == 0, f"{proc.args[-3:]}\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    return proc


def ffprobe(path, *what):
    out = subprocess.run(["ffprobe", "-v", "error", *what, "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_engine_admission_takes_its_rules_from_the_queue_script(admission):
    assert admission.limits == lv_admission.lvlock_limits() and admission.limits["cores"] >= 1


def test_engine_loudnorm_peak_after_aac(admission, tmp_path):
    """A narration peaking near 0 dBFS must end <= -1.5 dBTP after AAC (loudnorm stops there on purpose; qa allows -1)."""
    src, sr = tmp_path / "loud.wav", 24000
    random.seed(1)
    frames = bytearray()
    for i in range(sr * 40):
        t = i / sr
        env = max(0, math.sin(2 * math.pi * 3 * t)) ** 2  # syllable-like bursts at about -28 LUFS
        x = 0.99 if i % (sr * 2) < 3 else 0.12 * env * (math.sin(2 * math.pi * 180 * t) + 0.5 * random.uniform(-1, 1))  # plus spikes near 0 dBFS
        frames += struct.pack("<h", int(x * 32767))
    with wave.open(str(src), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    code = (
        "import json, subprocess, sys; sys.path.insert(0, sys.argv[1]); import lv_common, lv_render; "
        "lv_render.loudnorm(sys.argv[2], sys.argv[3]); "
        "subprocess.run(['ffmpeg','-y','-v','error','-i',sys.argv[3],'-c:a','aac','-b:a','160k',sys.argv[4]], check=True); "
        "print(json.dumps(lv_common.ebur(sys.argv[4])))"
    )
    proc = ok(admission.run([str(VENV_PYTHON), "-c", code, str(HERE), str(src), str(tmp_path / "n.wav"), str(tmp_path / "n.mp4")]))
    loud, tp = json.loads(proc.stdout.strip().splitlines()[-1])
    assert tp <= -1.5, tp
    assert -17.5 <= loud <= -14.5, loud


def test_engine_init_copies_the_design_system(engine):
    ok(engine.through("init"))
    ds = engine.folder / "_ds"
    assert (ds / "theme.css").read_text().startswith((HERE.parent / "design" / "components.css").read_text())
    assert (ds / "runtime.js").exists() and (ds / "fonts").is_dir()


def test_engine_narrate_matches_the_old_engine(engine):
    """The English voice is deterministic: the scene audio equals what the old engine wrote, without the 0.8 s of silence at its end (since #978 the
    narration adds it, so a longer pause voices nothing again); timing, captions and narration.wav differ from it only by the padding of each scene
    to whole frames (s06) and the 9-decimal times, and are fixed in the golden folder."""
    ok(engine.through("narrate"))
    d = engine.folder
    assert json.loads((d / "timing.json").read_text()) == json.loads((GOLDEN / "timing.json").read_text())
    assert (d / "captions.srt").read_text() == (GOLDEN / "captions.srt").read_text()
    for line in (GOLDEN / "english-audio.sha256").read_text().splitlines():
        digest, name = line.split()
        assert sha(d / name) == digest, name  # narration.wav and each audio/<scene>.wav


def test_engine_dub_fits_the_english_scene_times(engine):
    ok(engine.through("dub"))
    info = json.loads((engine.folder / "es" / "dub.json").read_text())
    assert info["over"] == [] and [s["id"] for s in info["scenes"]] == ["a1", "a2", "a3"], info
    assert json.loads((engine.folder / "script.json").read_text())["dubs"] == ["es"]
    assert (engine.folder / "es" / "captions.srt").exists()


def test_engine_lint_has_no_failures(engine):
    ok(engine.through("lint"))
    issues = json.loads((engine.folder / "lint.json").read_text())
    assert [i for i in issues if i["level"] == "FAIL"] == [], issues


def test_engine_stills_write_frames_and_contact_sheets(engine):
    ok(engine.through("stills"))
    assert len(list((engine.folder / "stills").glob("*.png"))) >= 9
    assert (engine.folder / "contact-1.png").exists()


def test_engine_render_writes_chapters_tracks_and_soft_subtitles_only(engine):
    ok(engine.through("render"))
    d = engine.folder
    timing = json.loads((d / "timing.json").read_text())
    assert not (d / "video-captioned.mp4").exists(), "captions are never burned in"
    assert "Result: PASS" in (d / "claims.md").read_text()
    chapters = ffprobe(d / "video.mp4", "-show_chapters")["chapters"]
    assert [c["tags"]["title"] for c in chapters] == ["Start", "Finish"]
    assert abs(float(chapters[1]["start_time"]) - timing["scenes"][2]["start"]) < 0.05
    streams = ffprobe(d / "video.mp4", "-show_streams")["streams"]
    kinds = [s["codec_type"] for s in streams]
    assert kinds.count("audio") == 2 and kinds.count("subtitle") == 2 and kinds.count("video") == 1, kinds
    assert (d / "thumbnail.png").exists()


def test_engine_qa_passes(engine):
    ok(engine.through("qa"))
    rows = json.loads((engine.folder / "qa.json").read_text())
    assert [r for r in rows if r["level"] == "FAIL"] == [], rows
    assert {r["check"] for r in rows} >= {"audio/loudness", "audio/true-peak", "chapters/video", "dub/tracks"}
    assert (engine.folder / "transcript-en.txt").exists()


def test_engine_second_narrate_and_qa_reuse_and_full_makes_all_again(engine):
    """Rule 5 end to end: an all-hit narrate keeps every scene; qa reuses the transcriptions and spot-checks one kept scene; qa --full redoes all."""
    ok(engine.through("qa"))
    d = engine.folder

    def run(*args):
        return ok(engine.admission.run([str(VENV_PYTHON), str(HERE / "lv.py"), *args[:1], str(d), *args[1:]]))

    first = (d / "qa.md").read_text()
    assert "0 scene(s) transcribed again" not in first  # the first qa transcribed everything
    assert "0 scene(s) voiced, 3 kept" in run("narrate").stdout  # nothing changed: every scene kept
    run("qa")
    again = (d / "qa.md").read_text()
    assert "0 scene(s) transcribed again, 6 reused" in again and "| PASS | voice/stale-check |" in again, again
    assert again.count("voice/stale-check") == 1
    run("qa", "--full")
    full = (d / "qa.md").read_text()
    assert "6 scene(s) transcribed again, 0 reused" in full and "| PASS | voice/stale-check |" in full, full


def test_engine_player_page_has_one_picture_and_voice_file_per_chapter(engine):
    ok(engine.through("player"))
    p = engine.folder / "player"
    assert {f.name for f in p.glob("*.mp4")} == {"picture-c1.mp4", "picture-c2.mp4", "voice-en-c1.mp4", "voice-en-c2.mp4", "voice-es-c1.mp4", "voice-es-c2.mp4"}
    page = (p / "index.html").read_text()
    assert '"plugin": "1.2.3"' in page  # the engine version stays in the page


def test_engine_package_writes_the_reader_files(engine):
    ok(engine.through("package"))
    pk = engine.media / "videos" / "900-parity-test" / "l1"
    assert {f.name for f in pk.iterdir()} == {"lesson.js", "lesson.json", "picture.mp4", "poster.png", "voice-en.m4a", "voice-es.m4a"}
    data = json.loads((pk / "lesson.json").read_text())
    assert data["id"] == "900-parity-test/l1" and data["plugin"] == "1.2.3" and [c["title"] for c in data["chapters"]] == ["Start", "Finish"]
    assert (engine.media / "video-masters" / "900-parity-test" / "l1" / "video.mp4").exists()


@pytest.mark.parametrize("name", ["timing.json", "captions.srt", "english-audio.sha256"])
def test_golden_files_exist(name):
    assert (GOLDEN / name).is_file(), f"{name} is missing: regenerate it from the old engine on the sample lesson"
