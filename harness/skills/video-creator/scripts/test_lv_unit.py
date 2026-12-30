"""Unit tests of the video-creator engine. They import no Playwright, no Kokoro and call no ffmpeg, so they run in CI with an empty HOME."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import lv
import lv_admission
import lv_dub
import lv_ingest
import lv_narrate
import lv_package
import lv_qa
import lv_render
import lv_voice
import lv_wer
from lv_admission import Admission, AdmissionTimeout, lvlock_limits

HERE = Path(__file__).resolve().parent

# --- wer: numbers, halves and respelled names are not voice errors; a dropped word still is ---------------------------

PRON = {"ChatGPT": "chat ye pe te", "AI Basics Course": "ei ai Faundeishons"}
WER_ZERO = [
    ("Three and a half hours, in two sittings.", "3.5 hours in two sittings.", "en", ()),
    ("O branco tem catorze. O amarelo vinte e uma.", "O branco tem 14. O amarelo 21.", "pt-PT", ()),
    ("cuarenta y cinco minutos, diecinueve, veintiuno", "45 minutos, 19, 21", "es", ()),
    ("AI Basics Course, dentro de ChatGPT.", "y iphone deasons, dentro de chat y epete.", "es", PRON),
    ("Assim aprendes IA e conduz cada controlo.", "Assim aprendezia e conduzca de controle.", "pt-PT", ()),
    ("In twenty twenty nine, two hundred sixty five", "In 2029, 265", "en", ()),  # years and hundreds, 2026-12-08
    ("em dois mil e vinte e nove, dois mil e quarenta, duzentos e sessenta e cinco euros", "em 2029, 2040, 265€", "pt-PT", ()),
    ("en dos mil veintiocho, doscientos treinta, dos mil treinta y seis", "en 2028, 230, 2036", "es", ()),
]
WER_ERRORS = [  # known positives: each has a real difference and must not read as zero
    ("Necesita una cuenta gratuita de ChatGPT.", "Necesita una gratuita de chat y epete.", "es", PRON, ("cuenta", "")),
    ("Three and a half hours.", "Five hours.", "en", (), None),
    ("Son dos horas de lectura.", "Son tres horas de lectura.", "es", (), None),
    ("In twenty twenty nine.", "In 2039.", "en", (), None),  # a wrong year still counts
    ("Aprender: Introduction to Claude Cowork.", "Sobre: introductio en toklo kwerke.", "es", ["Introduction", "Claude", "Cowork"], None),
]


@pytest.mark.parametrize("ref,hyp,lang,names", WER_ZERO)
def test_wer_ignores_spelling_numbers_and_names(ref, hyp, lang, names):
    w, diffs = lv_wer.wer(ref, hyp, lang, names)
    assert w == 0, diffs


@pytest.mark.parametrize("ref,hyp,lang,names,pair", WER_ERRORS)
def test_wer_still_counts_a_real_difference(ref, hyp, lang, names, pair):
    w, diffs = lv_wer.wer(ref, hyp, lang, names)
    assert w > 0, diffs
    assert pair is None or pair in diffs, diffs


# --- the picture check: a slide that only drifts is still, a moving picture is not --------------------------------------


def test_a_drifting_slide_is_still_and_a_moving_picture_is_not():
    drift = b"".join(bytes([200 + (i % 2)]) * 500 + bytes([200]) * 2380 for i in range(21))  # 10 s, change 0.17 of 255: under the bar
    moving = b"".join(bytes([200]) * (i * 100) + bytes([40]) * 100 + bytes([200]) * (2780 - i * 100) for i in range(21))
    assert lv_qa.still_picture(drift) == (0.0, [(0.0, 10.0)])
    assert lv_qa.still_picture(moving) == (1.0, [])
    share, stills = lv_qa.still_picture(moving + drift)
    assert stills == [(10.5, 10.0)] and 0.5 < share < 0.52  # the stretch is named where it starts


# --- themes: see test_lv_theme.py ---------------------------------------------------------------------------------------


def test_init_without_a_theme_name_stops(tmp_path):
    r = subprocess.run([sys.executable, str(HERE / "lv.py"), "init", str(tmp_path / "y"), "--theme"], capture_output=True, text=True)
    assert r.returncode != 0 and "needs a name" in r.stderr, r


def test_themes_command_lists_the_pack_folder_in_lv_themes(tmp_path):
    (tmp_path / "acme.css").write_text("/* acme */\n")
    (tmp_path / "acme-belts.css").write_text(".x{}\n")
    (tmp_path / "acme.json").write_text('{"extra_css": "acme-belts.css"}')
    r = subprocess.run([sys.executable, str(HERE / "lv.py"), "themes"], capture_output=True, text=True, env={**os.environ, "LV_THEMES": str(tmp_path)})
    assert r.returncode == 0 and "LV_THEMES: acme\n" in r.stdout and "acme-belts" not in r.stdout, r


def test_command_line_usage_codes():
    for argv in ([], ["bogus", "x"], ["lint"]):
        r = subprocess.run([sys.executable, str(HERE / "lv.py"), *argv], capture_output=True, text=True)
        assert r.returncode == 2 and "lv.py init" in r.stdout, (argv, r)


def test_script_format_sets_the_frame_size(tmp_path):
    """lv.py reads "format" from DIR/script.json before lv_common fixes W, H; an unknown value stops the run."""
    probe = "import sys; sys.argv=['lv.py', 'lint', sys.argv[1]]; import lv; import lv_common; print(lv_common.W, lv_common.H)"
    env = {k: v for k, v in os.environ.items() if k != "LV_FORMAT"}
    for fmt, size in (("portrait", "1080 1920"), ("landscape", "1920 1080")):
        (tmp_path / "script.json").write_text(f'{{"format": "{fmt}"}}')
        r = subprocess.run([sys.executable, "-c", probe, str(tmp_path)], capture_output=True, text=True, cwd=HERE, env=env, check=False)
        assert r.returncode == 0 and r.stdout.split()[-2:] == size.split(), (fmt, r)
    (tmp_path / "script.json").write_text('{"format": "square"}')
    r = subprocess.run([sys.executable, "-c", probe, str(tmp_path)], capture_output=True, text=True, cwd=HERE, env=env, check=False)
    assert r.returncode != 0 and "square" in r.stderr, r


# --- small pure helpers -----------------------------------------------------------------------------------------------


def test_sentences_cues_and_caption_chunks():
    assert lv_voice.sentences("First one.  Second [[cue]]one! Third?") == ["First one.", "Second [[cue]]one!", "Third?"]
    assert lv_voice.PAUSE.split("a [pause 0.6] b") == ["a ", "0.6", " b"]
    long = " ".join(f"w{i}" for i in range(25))
    chunks = lv_voice.chunk_caption(long)
    assert " ".join(chunks) == long and all(len(c.split()) <= 11 + 2 for c in chunks), chunks
    assert lv_voice.chunk_caption("short line") == ["short line"]


@pytest.mark.parametrize("captions_of", ["narrate", "dub"])
def test_a_replaced_phrase_is_never_split_over_two_captions(captions_of):
    shown = "This page was checked on the twenty sixth of September twenty twenty-seven by the team."
    S = {"caption_replace": {"September twenty twenty-seven": "September 2027"}}
    if captions_of == "narrate":
        x = lv_narrate.Narrator(S, None)
        x.caption_chunks(shown, 10.0)
    else:
        x = object.__new__(lv_dub.Dubber)
        x.S, x.caps = S, []
        x.add_captions(shown, 0.0, 10.0)
    assert " ".join(c["text"] for c in x.caps) == shown.replace("September twenty twenty-seven", "September 2027"), x.caps
    assert [c["start"] for c in x.caps] == sorted(c["start"] for c in x.caps) and x.caps[0]["start"] == 0, x.caps


def test_chapters_start_at_zero_and_end_at_the_next_start():
    S = {"title": "T"}
    T = {"duration": 30.0, "chapters": [{"title": "B", "start": 10.0}, {"title": "C", "start": 20.0}]}
    assert lv_render.chapters_of(S, T) == [
        {"title": "Introduction", "start": 0.0, "end": 10.0},
        {"title": "B", "start": 10.0, "end": 20.0},
        {"title": "C", "start": 20.0, "end": 30.0},
    ]
    assert lv_render.chapters_of(S, {"duration": 5.0}) == [{"title": "T", "start": 0.0, "end": 5.0}]


def test_vtt_cues_are_read_back_as_seconds():
    vtt = "WEBVTT\n\n00:00:01.500 --> 00:00:03.250\nHello there\n\n00:01:00.000 --> 00:01:02.000\nSecond\n"
    assert lv_package.parse_vtt(vtt) == [[1.5, 3.25, "Hello there"], [60.0, 62.0, "Second"]]


def test_the_engine_version_is_kept_in_the_skill():
    assert lv_package.ENGINE_VERSION == "1.2.3"


# --- the admission of the engine-driving tests ------------------------------------------------------------------------

LVLOCK_TEXT = 'if [ "$C" -lt "${LV_MIN_CPU_FREE:-25}" ] || [ "${F:-100}" -lt "${LV_MIN_FREE:-20}" ]; then\nGOVC=("$G" --cores 4 --max-wait 0 --)\n'


def test_limits_are_read_from_the_queue_script(tmp_path):
    f = tmp_path / "lvlock.sh"
    f.write_text(LVLOCK_TEXT)
    assert lvlock_limits(f) == {"min_cpu_free": 25, "min_free": 20, "cores": 4}
    f.write_text("no limits here\n")
    with pytest.raises(AssertionError, match="no longer shows"):
        lvlock_limits(f)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


LIMITS = {"min_cpu_free": 25, "min_free": 20, "cores": 4}


def test_a_busy_machine_past_the_deadline_fails_naming_the_wait():
    clock = FakeClock()
    adm = Admission(clock.now + 10, LIMITS, read=lambda: (10, 50), clock=clock, sleep=clock.sleep)
    with pytest.raises(AdmissionTimeout, match=r"waited \d+s for the machine .*free processor 10% below 25%"):
        adm.wait_machine()
    assert adm.waited >= 10


def test_the_machine_going_idle_ends_the_wait():
    clock = FakeClock()
    readings = iter([(5, 50), (20, 50), (40, 50)])
    adm = Admission(clock.now + 60, LIMITS, read=lambda: next(readings), clock=clock, sleep=clock.sleep)
    adm.wait_machine()
    assert 0 < adm.waited < 60


def fake_govrun(tmp_path):
    """Takes govrun's arguments, optionally sleeps FAKE_GOVRUN_DELAY (cores handed over late), then runs the command."""
    g = tmp_path / "govrun"
    g.write_text('#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift\n[ -n "$FAKE_GOVRUN_DELAY" ] && sleep "$FAKE_GOVRUN_DELAY"\nexec "$@"\n')
    g.chmod(0o755)
    return g


def test_the_free_processor_decides_and_not_the_load(monkeypatch):
    """2026-12-28: a load of 92 with half of the processor free kept the voice tests out for 90 minutes."""
    monkeypatch.setattr(lv_admission.os, "getloadavg", lambda: (92.0, 90.0, 80.0))
    monkeypatch.setattr(lv_admission.time, "sleep", lambda s: None)
    monkeypatch.setattr(lv_admission.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "free percentage: 54%", ""))
    for busy, starts in (("0.55", True), ("0.75", True), ("0.80", False)):
        monkeypatch.setenv("GOVRUN_CPU_BUSY", busy)
        clock = FakeClock()
        adm = Admission(clock.now + 10, LIMITS, clock=clock, sleep=clock.sleep)
        if starts:
            adm.wait_machine()
            assert adm.waited == 0, busy
        else:
            with pytest.raises(AdmissionTimeout, match="free processor 20% below 25%"):
                adm.wait_machine()


def idle():
    return 100, 100


def test_cores_free_in_time_run_the_command(tmp_path):
    adm = Admission(time.time() + 120, LIMITS, govrun=fake_govrun(tmp_path), read=idle)
    proc = adm.run([sys.executable, "-c", "print('engine ran')"])
    assert proc.returncode == 0 and "engine ran" in proc.stdout, proc


def test_cores_that_become_free_only_after_the_deadline_do_not_start_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GOVRUN_DELAY", "3")
    marker = tmp_path / "started"
    adm = Admission(time.time() + 1.5, LIMITS, govrun=fake_govrun(tmp_path), read=idle)
    with pytest.raises(AdmissionTimeout, match=r"waited \d+s for 4 cores and the deadline passed"):
        adm.run([sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"])
    assert not marker.exists(), "the engine ran past the deadline"


def test_a_step_that_runs_too_long_is_stopped_after_its_own_timeout(tmp_path):
    adm = Admission(time.time() + 120, LIMITS, govrun=fake_govrun(tmp_path), read=idle, step_timeout=1)
    proc = adm.run([sys.executable, "-c", "import time; time.sleep(30)"])
    assert proc.returncode == lv_admission.EX_STEP_TIMEOUT and "ran past" in proc.stderr, proc


def test_shared_name_respellings_reach_english_voices_only():
    from lv_common import pronounce

    assert pronounce({})["Nguyen"] == "Win"
    assert pronounce({"pronounce": {"Nguyen": "Nwin"}})["Nguyen"] == "Nwin"  # the project's own wins
    assert "Nguyen" not in pronounce({"lang": "pt-PT"})  # an English respelling misleads a Portuguese voice


# --- a heavy command asks for cores once, and passes its result on ----------------------------------------------------

def test_a_heavy_command_runs_under_the_core_budget(tmp_path, monkeypatch):
    seen = tmp_path / "args"
    g = tmp_path / "govrun"
    g.write_text(f'#!/bin/sh\necho "$@" > "{seen}"\nexit 7\n')
    g.chmod(0o755)
    monkeypatch.setattr(lv, "GOVRUN", g)
    monkeypatch.delenv("GOVRUN_CORES", raising=False)
    assert lv.main(["lv.py", "render", "DIR", "--full"]) == 7
    assert seen.read_text().split()[:2] == ["--cores", "4"]
    assert seen.read_text().split()[-4:] == ["lv.py", "render", "DIR", "--full"]


@pytest.mark.parametrize("argv,cores", [
    (["dub", "DIR", "pt-PT"], "1"), (["dub", "DIR", "es"], "4"), (["dub", "DIR"], "4"), (["set", "DIR"], "2"), (["render", "DIR", "pt-PT"], "4")])
def test_only_a_dub_with_an_online_voice_takes_one_core(argv, cores):
    assert lv.cores_of(["lv.py", *argv]) == cores


def test_no_second_queue_inside_a_budget_and_none_for_a_light_command(tmp_path, monkeypatch):
    g = tmp_path / "govrun"
    g.write_text("#!/bin/sh\nexit 7\n")
    g.chmod(0o755)
    monkeypatch.setattr(lv, "GOVRUN", g)
    monkeypatch.setenv("GOVRUN_CORES", "4")
    assert lv.under_core_budget(["lv.py", "render", "DIR"]) is None
    monkeypatch.delenv("GOVRUN_CORES")
    assert lv.under_core_budget(["lv.py", "factcheck", "DIR"]) is None
    monkeypatch.setattr(lv, "GOVRUN", tmp_path / "missing")  # another machine: no limiter, start at once
    assert lv.under_core_budget(["lv.py", "render", "DIR"]) is None


def test_ingest_reads_the_size_of_a_picture_and_of_a_drawing(tmp_path, monkeypatch):
    """2026-12-28: a WebP picture with the name .png stopped the import of an article."""
    monkeypatch.setattr(lv_ingest, "sh", lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="2401,1000\n"))
    assert lv_ingest.Ingest.size_of(b"RIFF", ".png", tmp_path / "img.png") == (2401, 1000)
    assert lv_ingest.Ingest.size_of(b'<svg viewBox="0 0 24 12">', ".svg", tmp_path / "a.svg") == (24.0, 12.0)
