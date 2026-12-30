"""The voices of the other languages run beside the drawing, go on after the online service stops them, and end before the tracks are joined."""

import threading

import pytest

import lv_film
import lv_voices


@pytest.fixture
def dub(monkeypatch, tmp_path):
    """A service that is cut short `cuts` times; it writes and removes pending.txt as cmd_dub does."""
    calls, cuts = [], {"n": 0}

    def fake(d, lang, full=False):
        calls.append((lang, full))
        p = tmp_path / lang / "pending.txt"
        p.parent.mkdir(exist_ok=True)
        if lang == "pt-PT" and cuts["n"] > 0:
            cuts["n"] -= 1
            p.write_text("429\n")
            return False
        p.unlink(missing_ok=True)
        return lang != "too-long"

    monkeypatch.setattr(lv_voices, "cmd_dub", fake)
    monkeypatch.setattr(lv_voices, "PAUSE_S", 0)
    return tmp_path, calls, cuts


def test_the_online_voice_comes_last_and_goes_on_after_a_stop(dub):
    d, calls, cuts = dub
    cuts["n"] = 2
    with lv_voices.Voices(d, ["pt-PT", "es"], True) as v:
        v.wait()
    assert calls == [("es", True), ("pt-PT", True), ("pt-PT", False), ("pt-PT", False)]  # --full only once: the next run keeps the finished scenes
    assert not (d / "pt-PT" / "pending.txt").exists()


def test_it_gives_up_after_the_last_try_and_never_repeats_a_long_text(dub):
    d, calls, cuts = dub
    cuts["n"] = 99
    with lv_voices.Voices(d, ["pt-PT", "too-long"]) as v:
        v.wait()
    assert calls.count(("pt-PT", False)) == lv_voices.TRIES and calls.count(("too-long", False)) == 1


def test_a_fault_in_the_drawing_ends_the_pause(dub, monkeypatch):
    d, calls, cuts = dub
    cuts["n"] = 99
    monkeypatch.setattr(lv_voices, "PAUSE_S", 600)
    with pytest.raises(ValueError, match="no Blender"), lv_voices.Voices(d, ["pt-PT"]):
        raise ValueError("no Blender")
    assert len(calls) <= 1


def test_a_fault_in_a_voice_reaches_the_caller(dub, monkeypatch):
    monkeypatch.setattr(lv_voices, "cmd_dub", lambda *a: (_ for _ in ()).throw(SystemExit("es: scene x missing")))
    with pytest.raises(SystemExit, match="scene x missing"), lv_voices.Voices(dub[0], ["es"]) as v:
        v.wait()


@pytest.mark.parametrize("lesson", [None, {"slug": "x", "n": 1}])
def test_make_draws_while_it_speaks_and_a_lesson_gets_no_phone_copy(tmp_path, monkeypatch, lesson):
    """The drawing waits for the voice to start and the voice for the drawing: one after the other would never end."""
    import lv_package
    import lv_qa

    drawing, speaking, log = threading.Event(), threading.Event(), []

    def voice(d, lang, full=False):
        speaking.set()
        assert drawing.wait(10)
        log.append("voice")
        return True

    def draw(d, job, size):
        drawing.set()
        assert speaking.wait(10)

    F = {"title": "T", "look": "studio", "scenes": [], "dubs": {"es": {}}, **({"lesson": lesson} if lesson else {})}
    (tmp_path / "draft").mkdir()
    (tmp_path / "draft" / "film.sha").write_text("s")
    (tmp_path / "draft" / "approved.txt").write_text("s the operator: yes")
    (tmp_path / "timing.json").write_text('{"duration": 9, "scenes": [{"end": 9}]}')
    (tmp_path / "narration.wav").write_bytes(b"")
    for name, f in {"read_film": lambda d: F, "film_hash": lambda d: "s", "compile_film": lambda *a: {"scenes": []}, "fit_timing": lambda d: [], "cmd_factcheck": lambda *a, **k: [], "report": lambda i: [], "load": lambda d: {"title": "T", **({"dubs": ["es"]} if log else {})}}.items():
        monkeypatch.setattr(lv_film, name, f)
    monkeypatch.setattr(lv_voices, "cmd_dub", voice)
    monkeypatch.setattr(lv_film.lv_studio, "prepare", lambda *a: {"real": [], "surface": []})
    monkeypatch.setattr(lv_film.lv_studio, "draw", draw)
    monkeypatch.setattr(lv_film.lv_studio, "join", lambda *a: None)
    monkeypatch.setattr(lv_film.subprocess, "run", lambda *a, **k: None)
    for name in ("loudnorm", "write_ffmeta", "mux_soft"):
        monkeypatch.setattr(lv_film.lv_render, name, lambda *a, **k: None)
    monkeypatch.setattr(lv_film.lv_render, "cmd_tracks", lambda d: log.append("tracks"))
    monkeypatch.setattr(lv_qa, "cmd_qa", lambda *a: log.append("qa") or True)
    monkeypatch.setattr(lv_package, "cmd_player", lambda *a: log.append("player"))
    monkeypatch.setattr(lv_package, "cmd_phone", lambda *a: log.append("phone"))
    assert lv_film.cmd_make(tmp_path)
    assert log == ["voice", "tracks", "qa", "player"] + ([] if lesson else ["phone"])
