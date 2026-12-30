"""The player in a real browser: a chapter with a "check" stops at its end, asks, and goes on; the reader data carries the question."""

import shutil
import subprocess

import pytest

import lv_film
import lv_package
from lv_browser import browser

CHECK = {"ask": "May it go in?", "options": ["Yes", "No"], "right": 2, "why": "It is confidential.", "dubs": {"es": {"ask": "¿Puede entrar?"}}}
ST = {"storage_key": "lv-test:", "lessons_global": "LV_LESSONS"}


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("no ffmpeg")
    d = tmp_path_factory.mktemp("player")
    for name, secs in (("whole", 4), ("c1", 2), ("c2", 2)):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=red:s=64x36:r=10:d={secs}", "-c:v", "libvpx", str(d / f"{name}.webm")], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", str(secs), str(d / f"{name}.wav")], check=True)
    return d


def lesson(split, checks=(CHECK, None)):
    chapters = [{"title": t, "start": a, "end": b, **({"check": c} if c else {})} for t, a, b, c in (("One", 0, 2, checks[0]), ("Two", 2, 4, checks[1]))]
    seg = lambda n, a, b: {"start": a, "end": b, "picture": f"{n}.webm", "voices": {"en": f"{n}.wav"}}  # noqa: E731
    return {"id": "t", "title": "T", "brand": "", "duration": 4, "chapters": chapters, "voices": {"en": {"name": "English"}}, "subs": {}, "segments": [seg("c1", 0, 2), seg("c2", 2, 4)] if split else [seg("whole", 0, 4)]}


@pytest.fixture
def page(media, monkeypatch):
    monkeypatch.setattr(lv_package.lv_theme, "player_vars", lambda st: {"LIGHT": "", "DARK": ""})
    with pytest.importorskip("playwright.sync_api").sync_playwright() as p:
        b = browser(p)
        pg = b.new_page(viewport={"width": 390, "height": 700})
        faults = []
        pg.on("pageerror", lambda e: faults.append(str(e)))

        def show(data):
            (media / "index.html").write_text(lv_package.player_page(data, ST))
            pg.goto((media / "index.html").as_uri())
            pg.click("#big")
            return pg

        yield show
        b.close()
        assert not faults


@pytest.mark.parametrize("split", [False, True])
def test_a_chapter_stops_asks_and_goes_on(page, split):
    pg = page(lesson(split))
    pg.wait_for_selector("#ask:not([hidden])", timeout=8000)
    assert pg.evaluate("document.getElementById('v').paused") and pg.inner_text("#askq") == "May it go in?"
    pg.keyboard.press("k")  # the player keys sleep while a question is open
    assert pg.is_visible("#ask")
    pg.click("text=Yes")
    assert "Not this one. It is confidential." in pg.inner_text("#ask") and pg.locator(".right").inner_text() == "✓ No"
    pg.click("text=Continue")
    pg.wait_for_function("document.getElementById('chname').textContent==='Two'", timeout=8000)
    assert pg.is_hidden("#ask")
    pg.wait_for_function("!document.getElementById('watched').hidden", timeout=8000)


def test_the_fixed_texts_follow_the_voice_language(page):
    data = lesson(False)
    data["voices"] = {"pt-PT": {"name": "Português"}}
    data["segments"][0]["voices"] = {"pt-PT": "whole.wav"}
    pg = page(data)
    pg.wait_for_selector("#ask:not([hidden])", timeout=8000)
    assert pg.inner_text(".skip") == "Saltar a pergunta"
    pg.click("text=Yes")
    assert "Não é esta. It is confidential." in pg.inner_text("#ask") and pg.inner_text(".go") == "Continuar"


def test_the_last_chapter_asks_and_a_seek_over_the_end_does_not(page):
    pg = page(lesson(False, (CHECK, CHECK)))
    pg.click("#chb")
    pg.click(".menu >> text=Two")
    pg.wait_for_selector("#ask:not([hidden])", timeout=8000)
    assert pg.evaluate("document.getElementById('v').currentTime") > 3
    pg.click("text=Skip the question")
    pg.wait_for_function("document.getElementById('v').ended", timeout=8000)


def test_a_lesson_without_questions_never_stops(page):
    pg = page(lesson(True, (None, None)))
    pg.wait_for_function("!document.getElementById('watched').hidden", timeout=9000)
    assert pg.is_hidden("#ask")


def test_the_question_reaches_its_chapter():
    S = {"scenes": [{"id": "a", "chapter": "One", "check": CHECK}, {"id": "b"}, {"id": "c", "chapter": "Two"}]}
    T = {"duration": 9, "scenes": [{"start": 0.0}, {"start": 3.0}, {"start": 6.1234}], "chapters": [{"title": "One", "start": 0.0}, {"title": "Two", "start": 6.1234}]}
    one, two = lv_package.chapters_with_checks(S, T)
    assert one["check"] is CHECK and one["end"] == 6.123 and "check" not in two


@pytest.mark.parametrize("change", [{"right": 3}, {"right": 0}, {"options": ["one"]}, {"why": ""}, {"ask": None}])
def test_a_bad_question_is_refused(change):
    lv_film.check_fault({"id": "a", "chapter": "One", "check": CHECK})
    with pytest.raises(lv_film.FilmError):
        lv_film.check_fault({"id": "a", "chapter": "One", "check": {**CHECK, **change}})
    with pytest.raises(lv_film.FilmError):
        lv_film.check_fault({"id": "a", "check": CHECK})
