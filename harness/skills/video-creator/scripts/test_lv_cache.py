"""Tests of the scene cache (lv_cache) and of narrate and qa on top of it. Named after the invariants they guard:

INV-1  a video made with reuse equals one made with --full from the same inputs (audio, timing, captions).
INV-2  a change to any input of a scene makes that scene again; an unreadable input, a missing file or an unreadable record means make again, never reuse.

The cache tests need only the standard library. The narrate and qa tests run the real narrate and qa code in the engine venv with a
stand-in voice (a sine tone per sentence), so they check the cache rules in seconds; they go through the same admission as the other engine tests.
"""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import lv_cache
from lv_admission import VENV_PYTHON

HERE = Path(__file__).resolve().parent
REAL_ENGINE_VERSION = lv_cache.engine_version  # saved before the autouse fixture replaces it
FIXTURE = HERE / "fixtures" / "lesson"

# ---- the cache itself -------------------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fixed_toolchain(monkeypatch):
    """The fingerprint is a pure function of two things the tests change on purpose."""
    state = {"engine": "e1", "tools": "t1"}
    monkeypatch.setattr(lv_cache, "engine_version", lambda kind: state["engine"])
    monkeypatch.setattr(lv_cache, "toolchain", lambda kind: {"t": state["tools"]})
    return state


def sample(kind, tag="v"):
    return {name: f"{tag}-{name}" for name in lv_cache.KINDS[kind]}


@pytest.mark.parametrize("kind,name", [(k, n) for k, names in lv_cache.KINDS.items() for n in names])
def test_inv2_a_change_of_one_declared_input_changes_the_key(kind, name):
    base = sample(kind)
    changed = {**base, name: "other"}
    assert lv_cache.scene_key(kind, base, "fp") != lv_cache.scene_key(kind, changed, "fp")
    assert lv_cache.scene_key(kind, base, "fp") == lv_cache.scene_key(kind, dict(reversed(list(base.items()))), "fp")


@pytest.mark.parametrize("kind", list(lv_cache.KINDS))
def test_inv2_a_missing_or_undeclared_input_raises(kind):
    base = sample(kind)
    with pytest.raises(ValueError):
        lv_cache.scene_key(kind, {k: v for k, v in list(base.items())[1:]}, "fp")
    with pytest.raises(ValueError):
        lv_cache.scene_key(kind, {**base, "extra": 1}, "fp")


def make(d, run, scene="s1", text="v", out="audio/s1.wav", body=b"audio"):
    inputs = sample("qa-voice", text)
    (d / out).parent.mkdir(exist_ok=True)
    (d / out).write_bytes(body)
    run.store(scene, inputs, [out], {"n": 1})
    return inputs


def test_inv2_a_kept_scene_is_a_hit_and_every_planted_fault_is_a_miss(tmp_path):
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        inputs = make(tmp_path, run)
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", inputs) == {"n": 1}
        assert run.lookup("s1", {**inputs, "lang": "x"}) is None  # one input changed
        assert run.lookup("s2", inputs) is None  # no record
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"], full=True) as run:
        assert run.lookup("s1", inputs) is None  # --full reuses nothing
    (tmp_path / "audio/s1.wav").write_bytes(b"edited")
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", inputs) is None  # an edited output file
    (tmp_path / "audio/s1.wav").unlink()
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", inputs) is None  # a deleted output file


def test_inv2_an_unreadable_record_gives_a_full_run_with_one_line(tmp_path, capsys):
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        inputs = make(tmp_path, run)
    (tmp_path / ".lvcache/manifest.json").write_text("{not json")
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", inputs) is None
    assert capsys.readouterr().out.count("unreadable") == 1
    (tmp_path / ".lvcache/manifest.json").write_text(json.dumps({"cache_version": 1, "kinds": {"qa-voice": {"s1": {"key": "x"}}}}))
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", inputs) is None  # a record of the wrong shape


def test_inv2_a_run_killed_between_the_output_and_the_record_leaves_a_miss(tmp_path):
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        make(tmp_path, run, text="old")
        new = sample("qa-voice", "new")
        (tmp_path / "audio/s1.wav").write_bytes(b"new audio")  # output rewritten, the process dies before store()
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        assert run.lookup("s1", new) is None
        assert run.lookup("s1", sample("qa-voice", "old")) is None  # the old record names a file that is gone


def test_inv2_a_changed_toolchain_makes_every_scene_a_miss(tmp_path, fixed_toolchain):
    with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
        inputs = make(tmp_path, run)
    for what in ("engine", "tools"):
        fixed_toolchain[what] += "-changed"
        with lv_cache.Run(tmp_path, "qa-voice", ["s1"]) as run:
            assert run.lookup("s1", inputs) is None, what
        fixed_toolchain[what] = fixed_toolchain[what].removesuffix("-changed")


def test_inv2_a_fingerprint_that_changes_during_a_run_leaves_no_record_from_then_on(tmp_path, fixed_toolchain):
    with lv_cache.Run(tmp_path, "qa-voice", ["s1", "s2"]) as run:
        make(tmp_path, run, "s1", out="audio/s1.wav")
        fixed_toolchain["engine"] = "deployed"
        with pytest.raises(lv_cache.StaleEngine):
            make(tmp_path, run, "s2", out="audio/s2.wav")
        with pytest.raises(lv_cache.StaleEngine):  # and it stays stopped
            make(tmp_path, run, "s3", out="audio/s3.wav")
    assert lv_cache.read_reused(tmp_path) == ["s1", "s2"]  # qa then checks every scene
    man = json.loads((tmp_path / ".lvcache/manifest.json").read_text())
    assert list(man["kinds"]["qa-voice"]) == ["s1"]


def test_inv2_only_a_raised_engine_version_changes_the_key_never_lint_tests_or_docs(tmp_path, monkeypatch):
    """The key hashes the scene's own inputs plus a version raised on purpose: an edit of lint, tests or docs keeps the cache warm."""
    skill = tmp_path / "video-creator"
    shutil.copytree(HERE.parent, skill, ignore=shutil.ignore_patterns("fixtures", "__pycache__", ".pytest_cache"))
    monkeypatch.setattr(lv_cache, "engine_version", REAL_ENGINE_VERSION)
    monkeypatch.setattr(lv_cache, "HERE", skill / "scripts")
    before = {k: lv_cache.fingerprint(k) for k in lv_cache.KINDS}
    for rel in ("scripts/lv_rules.py", "scripts/lv_qa.py", "scripts/test_lv_rules.py", "SKILL.md", "design/DESIGN.md"):
        with open(skill / rel, "a") as f:
            f.write("\n# edited\n")
    assert {k: lv_cache.fingerprint(k) for k in lv_cache.KINDS} == before
    versions = json.loads((skill / "scripts/engine-version.json").read_text())
    versions["render-soft"] += 1
    (skill / "scripts/engine-version.json").write_text(json.dumps(versions))
    after = {k: lv_cache.fingerprint(k) for k in lv_cache.KINDS}
    assert [k for k in after if after[k] != before[k]] == ["render-soft"]


LOCK_HOLDER = (
    "import sys, time; sys.path.insert(0, sys.argv[1]); import lv_cache\n"
    "with lv_cache.Run(sys.argv[2], 'narrate', []) as r:\n print('held', flush=True); time.sleep(60)\n"
)
LOCK_WAITER = (
    "import sys; sys.path.insert(0, sys.argv[1]); import lv_cache\n"
    "with lv_cache.Run(sys.argv[2], 'narrate', []) as r:\n print('got it', flush=True)\n"
)


def test_lock_a_second_run_waits_and_a_killed_holder_leaves_no_lock(tmp_path):
    env = {**os.environ, "PYTHONPATH": ""}
    holder = subprocess.Popen([sys.executable, "-c", LOCK_HOLDER, str(HERE), str(tmp_path)], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        waiter = subprocess.Popen([sys.executable, "-c", LOCK_WAITER, str(HERE), str(tmp_path)], stdout=subprocess.PIPE, text=True, env=env)
        assert waiter.stdout is not None
        first = waiter.stdout.readline()
        assert "waiting" in first  # one line says it waits
        time.sleep(1)
        assert waiter.poll() is None  # and it does wait
        holder.send_signal(signal.SIGKILL)
        assert waiter.stdout.readline().strip() == "got it"
        assert waiter.wait(timeout=30) == 0
    finally:
        holder.kill()


# ---- narrate and qa on top of it, with a stand-in voice ------------------------------------------------------------------------------

DRIVER = r'''
import hashlib, json, os, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import lv, lv_cache, lv_narrate, lv_qa
from lv_common import load
SR = 24000
MARK = os.environ["LV_FAKE_MARK"]
lv_cache.engine_version = lambda kind: os.environ.get("LV_FAKE_ENGINE", "e") + (open(MARK).read() if os.path.exists(MARK) else "")
lv_cache.toolchain = lambda kind: {"fake": 1}
count = {"say": 0, "transcribe": 0}

class FakeVoice:
    def __init__(self, spec, speed=1.0):
        self.speed = speed
    def say(self, text):
        count["say"] += 1
        if os.environ.get("LV_FAKE_FLIP") == f"say:{count['say']}":
            open(MARK, "w").write("deployed")
        k = int(hashlib.sha256(text.encode()).hexdigest()[:4], 16) % 200 + 200
        return (0.3 * np.sin(2 * np.pi * k * np.arange(3000 + 60 * len(text)) / SR)).astype(np.float32)

lv_narrate.Voice = FakeVoice
lv_narrate.model_id = lambda v: os.environ.get("LV_FAKE_MODEL") or None
if os.environ.get("LV_FAKE_FLIP") == "storyboard":
    orig = lv_narrate.write_storyboard
    lv_narrate.write_storyboard = lambda *a: (orig(*a), open(MARK, "w").write("deployed"))
def fake_transcribe(wav, lang="en"):
    count["transcribe"] += 1
    return "hello"
lv_qa.transcribe = fake_transcribe
lv_qa.whisper_id = lambda lang: "whisper-1"

d, step, rc, extra = sys.argv[2], sys.argv[3], 0, {}
if step == "narrate":
    rc = lv.main(["lv.py", "narrate", d, *sys.argv[4:]])
else:
    S = load(d)
    T = json.loads(open(os.path.join(d, "timing.json")).read())
    if step == "voice":
        with lv_cache.Run(d, "qa-voice", [s["id"] for s in S["scenes"]], "--full" in sys.argv) as run:
            sc = lv_qa.Scorer(run)
            lv_qa.voice_results(__import__("pathlib").Path(d), S, T, sc)
            extra = {"new": sc.new, "kept": sc.kept}
    if step == "spot":
        extra = {"row": lv_qa.stale_check(__import__("pathlib").Path(d), S)}
print("RESULT " + json.dumps({"rc": rc, **count, **extra}))
'''


@pytest.fixture
def drive(admission, tmp_path):
    def go(lesson, step, *flags, **env):
        e = {**os.environ, "LV_FAKE_MARK": str(tmp_path / "deploy-mark"), **{k: str(v) for k, v in env.items()}}
        e.setdefault("LV_FAKE_MODEL", "model-1")
        proc = admission.run([str(VENV_PYTHON), "-c", DRIVER, str(HERE), str(lesson), step, *flags], env=e)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
        assert line, f"{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
        return {**json.loads(line[7:]), "out": proc.stdout}

    return go


def lesson_copy(tmp_path, name="lesson", scenes=None):
    d = tmp_path / name
    shutil.copytree(FIXTURE, d, ignore=shutil.ignore_patterns("es"))
    if scenes is not None:
        S = json.loads((d / "script.json").read_text())
        S["scenes"] = scenes(S["scenes"])
        (d / "script.json").write_text(json.dumps(S))
    return d


def edit_script(d, fn):
    S = json.loads((d / "script.json").read_text())
    fn(S)
    (d / "script.json").write_text(json.dumps(S))


def audio_hashes(d):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((d / "audio").glob("*.wav"))}


def test_all_hit_narrate_refreshes_reuse_list(drive, tmp_path):
    d = lesson_copy(tmp_path)
    first = drive(d, "narrate")
    assert first["rc"] == 0 and first["say"] > 0 and lv_cache.read_reused(d) == []
    assert drive(d, "spot")["row"][0] == "SKIP"  # empty list: the check says it skipped
    again = drive(d, "narrate")
    assert again["rc"] == 0 and again["say"] == 0 and "0 scene(s) voiced, 3 kept" in again["out"]
    assert lv_cache.read_reused(d) == ["a1", "a2", "a3"]
    for _ in ("qa", "qa --full"):  # the list alone controls the check, --full or not
        spot = drive(d, "spot")
        assert spot["out"].count("spot check: voicing scene") == 1 and spot["row"][0] == "PASS", spot
    # a deploy between the last read and the list write: non-zero exit and a list that names every scene
    (d / ".lvcache/reused.json").write_text(json.dumps({"scenes": ["a1"]}))
    stale = drive(d, "narrate", LV_FAKE_FLIP="storyboard")
    assert stale["rc"] == 1 and "run this step again" in stale["out"]
    assert lv_cache.read_reused(d) == ["a1", "a2", "a3"]


def test_inv2_scene_order_added_removed_and_moved_scenes(drive, tmp_path):
    d = lesson_copy(tmp_path)
    drive(d, "narrate")
    drive(d, "voice")
    before = audio_hashes(d)

    def reshape(S):
        a1, a2, a3 = S["scenes"]
        new = {"id": "n1", "purpose": "content", "layout": "tags", "visual": "x", "narration": "A brand new scene."}
        S["scenes"] = [a3, new, a1]  # a2 removed, a3 moved to the front, n1 added

    edit_script(d, reshape)
    run = drive(d, "narrate")
    assert run["say"] == 1 and "1 scene(s) voiced, 2 kept" in run["out"]  # one sentence of one new scene
    after = audio_hashes(d)
    assert {k: after[k] for k in ("a1.wav", "a3.wav")} == {k: before[k] for k in ("a1.wav", "a3.wav")}
    assert sorted(lv_cache.read_reused(d)) == ["a1", "a3"]
    spot = drive(d, "spot")
    assert spot["out"].count("spot check: voicing scene") == 1 and spot["row"][0] == "PASS"


def test_inv2_only_new_scene_is_transcribed_again(drive, tmp_path):
    d = lesson_copy(tmp_path)
    drive(d, "narrate")
    assert drive(d, "voice")["new"] == 3  # nothing recorded yet
    assert drive(d, "voice")["new"] == 0
    assert drive(d, "voice", "--full")["new"] == 3  # --full transcribes every scene again
    edit_script(d, lambda S: S["scenes"].append({"id": "n1", "purpose": "content", "layout": "tags", "visual": "x", "narration": "One more scene."}))
    drive(d, "narrate")
    r = drive(d, "voice")
    assert (r["new"], r["kept"]) == (1, 3)  # only the new scene
    edit_script(d, lambda S: S.update(lang="en", pronounce={"scenes": "sceens"}))  # a scoring setting
    assert drive(d, "voice")["new"] == 4


def test_inv1_a_reuse_run_and_a_full_run_give_the_same_audio_and_timing(drive, tmp_path):
    a = lesson_copy(tmp_path, "a")
    drive(a, "narrate")
    edit_script(a, lambda S: S["scenes"][1].update(narration="[[a]]Each picture appears on its word. [[b]]Then the next scene begins, and it is now a good deal longer than before."))
    kept = drive(a, "narrate")
    assert "1 scene(s) voiced, 2 kept" in kept["out"]
    b = lesson_copy(tmp_path, "b")
    shutil.copy(a / "script.json", b / "script.json")
    drive(b, "narrate", "--full")
    assert audio_hashes(a) == audio_hashes(b)
    for name in ("narration.wav", "timing.json", "timing.js", "captions.srt", "captions.vtt", "storyboard.md"):
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_inv2_every_narrate_input_makes_the_scene_again(drive, tmp_path):
    d = lesson_copy(tmp_path)
    drive(d, "narrate")
    assert drive(d, "narrate")["say"] == 0
    assert drive(d, "narrate", LV_FAKE_MODEL="model-2")["say"] > 0  # a replaced model file
    edits = {
        "text": lambda S: S["scenes"][0].update(narration="Changed words here."),
        "speed": lambda S: S.update(speed=1.1),
        "gap": lambda S: S.update(gap=0.5),
        "lead_in": lambda S: S.update(lead_in=0.6),
        "pronounce": lambda S: S.update(pronounce={"test": "tess"}),
        "voice": lambda S: S.update(voice="kokoro:af_bella"),
    }
    for name, fn in edits.items():
        drive(d, "narrate", LV_FAKE_MODEL="model-2")
        edit_script(d, fn)
        assert drive(d, "narrate", LV_FAKE_MODEL="model-2")["say"] > 0, name


@pytest.mark.parametrize("change", [{"tail": 2.0}, {"min_dur": 30}])
def test_a_longer_pause_voices_nothing_again_and_equals_a_full_run(drive, tmp_path, change):
    """2026-12-28: longer pauses in a 15 minute lesson voiced all 77 scenes again (6 minutes)."""
    a = lesson_copy(tmp_path, "a")
    drive(a, "narrate")
    before = json.loads((a / "timing.json").read_text())["duration"]
    edit_script(a, lambda S: S["scenes"][0].update(change))
    assert drive(a, "narrate")["say"] == 0
    assert json.loads((a / "timing.json").read_text())["duration"] > before
    b = lesson_copy(tmp_path, "b")
    shutil.copy(a / "script.json", b / "script.json")
    drive(b, "narrate", "--full")
    for name in ("narration.wav", "timing.json", "captions.srt"):
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_inv2_an_unreadable_voice_model_makes_every_scene_again_and_records_nothing(drive, tmp_path):
    d = lesson_copy(tmp_path)
    drive(d, "narrate")
    r = drive(d, "narrate", LV_FAKE_MODEL="")
    assert r["say"] > 0 and r["rc"] == 0 and lv_cache.read_reused(d) == []
    shutil.rmtree(d / ".lvcache")
    assert drive(d, "narrate", "--full", LV_FAKE_MODEL="")["say"] > 0
    assert not (d / ".lvcache/manifest.json").exists()  # no scene record, also under --full


def test_inv2_a_deploy_during_narrate_stops_it_with_no_record_from_then_on(drive, tmp_path):
    d = lesson_copy(tmp_path)
    r = drive(d, "narrate", LV_FAKE_FLIP="say:3")
    assert r["rc"] == 1 and "run this step again" in r["out"]
    assert lv_cache.read_reused(d) == ["a1", "a2", "a3"]
    recorded = json.loads((d / ".lvcache/manifest.json").read_text())["kinds"]["narrate"]
    assert list(recorded) == ["a1"]  # the scene voiced before the deploy only
    assert not (d / "timing.json").exists()


def test_inv2_dub_reuse_misses_when_caption_replace_or_the_voice_model_changes(tmp_path, monkeypatch):
    import lv_dub

    class Wav:  # stands in for soundfile: the kept file is read as one sample
        @staticmethod
        def read(path, dtype=None):
            return [0.0], 24000

    monkeypatch.setattr(lv_dub, "dep", lambda name: Wav)
    (tmp_path / "es" / "audio").mkdir(parents=True)
    (tmp_path / "es" / "audio" / "a1.wav").write_bytes(b"x")
    inputs = {k: 1 for k in lv_cache.KINDS["dub"]} | {"caption_replace": {"%": "por cento"}, "model": "m1"}
    with lv_cache.Run(tmp_path, "dub", ["a1"]) as run:
        run.store("es/a1", inputs, ["es/audio/a1.wav"], {"caps": [{"start": 0.5, "end": 1.25, "text": "40 por cento"}], "report": {"id": "a1"}, "over": ""})
        d = object.__new__(lv_dub.Dubber)
        d.lang, d.t, d.run, d.model = "es", tmp_path / "es", run, "m1"
        d.track, d.caps, d.report, d.over = [], [], [], []
        assert d.reuse({"id": "a1", "start": 10.0}, inputs)  # control: the same inputs are reused
        assert d.caps == [{"start": 10.5, "end": 11.25, "text": "40 por cento"}]  # stored from the scene start, placed where it now starts
        assert d.reuse({"id": "a1", "start": 12.0}, inputs)  # a scene that only moved (same length, "samples") keeps its dub
        assert d.caps[-1] == {"start": 12.5, "end": 13.25, "text": "40 por cento"}
        for name, value in {"caption_replace": {"%": "pct"}, "model": "m2"}.items():
            assert not d.reuse({"id": "a1", "start": 10.0}, inputs | {name: value}), name
        d.model = None  # a model file that cannot be read: nothing is reused
        assert not d.reuse({"id": "a1", "start": 10.0}, inputs)
