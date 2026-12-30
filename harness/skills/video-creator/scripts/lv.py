#!/usr/bin/env python3
"""video-creator v1 (was lesson-video toolkit v3). Narration-first explainer videos from HTML scenes.

  lv.py init     DIR [--theme NAME|PATH.css] [--style modern|hybrid|street]  new project (or switch theme; a theme is found by name, see HAND.md): copies the design system, writes starter files
  lv.py theme    new NAME [--repo PATH] | check NAME_OR_PATH | sheet NAME_OR_PATH [--out PNG]  make, test and look at a theme pack for a repo
  lv.py make     DIR [--draft [--seen] | --approve "NAME: words"]  film.json -> draft for the owner, then the whole video in one command (FILM.md)
  lv.py set      DIR [SCENE ...]  voice and times first if film.json is newer, then set.jpg: the start, each camera stop and the end of each scene in the film's own place (SET.md)
  lv.py themes                the themes found at each level of the lookup (names only; LV_THEMES, the repo, sibling skills, the engine)
  lv.py ingest   DIR SOURCE   article URL / .pdf / .html / .md -> source/article.md + assets/ images + source/images.json
  lv.py lang     DIR LANG     start a language: DIR/LANG/script.json to translate (same scene ids)
  lv.py dub      DIR LANG     translated narration -> audio + captions fitted to the English scene times
  lv.py tracks   DIR          mux every "dubs" language into video.mp4 as audio + subtitle tracks (render does this too)
  lv.py player   DIR          DIR/player/: review player split per chapter (every file under 15 MB, for an Artifact) and video.html, one file with every medium inlined
  lv.py phone    DIR          DIR/phone/: H.264 High@4.0 MP4 (first voice), voice-<lang>.m4a, poster.jpg, lesson.json: plays in the iPhone file preview
  lv.py package  DIR [MEDIA]  the lesson as reader files (picture, voices, lesson.js) in MEDIA/videos/, masters in MEDIA/video-masters/
  lv.py narrate  DIR          script.json -> narration.wav, timing.json/js, captions.srt, storyboard.md (unchanged scenes keep their audio)
  lv.py lint     DIR          layout + timing checks on the HTML before rendering (fast)
  lv.py stills   DIR          key frames + contact sheet PNGs for visual review
  lv.py factcheck DIR         claims.json -> claims.md; exit 1 when a claim is unsupported or a number has no claim (render runs it first)
  lv.py render   DIR          frames -> video.mp4 with soft subtitles only (+ loudness-normalised narration, thumbnail.png); stops on a fact-check FAIL
  lv.py qa       DIR          full check of the rendered video -> qa.md / qa.json (exit 1 on any FAIL)

Every command takes --full: ignore the scene cache (.lvcache/) and make everything again.
The heavy commands wait for 4 cores of the Mac's shared budget first (govrun, up to 30 minutes); without govrun they start at once.
The engine is split into lv_*.py modules beside this file; this file only reads the command line.
"""

import os
import subprocess
import sys
from pathlib import Path

import lv_theme
import lv_theme_new
from lv_cache import StaleEngine
from lv_browser import cmd_lint, cmd_stills
from lv_common import VOICES, EdgeFailed, load
from lv_dub import cmd_dub
from lv_film import cmd_make
from lv_ingest import cmd_ingest
from lv_narrate import cmd_narrate
from lv_package import cmd_package, cmd_phone, cmd_player
from lv_project import cmd_init, cmd_lang
from lv_qa import cmd_qa
from lv_render import cmd_render, cmd_tracks
from lv_rules import cmd_factcheck
from lv_set import cmd_set


def run_narrate(d, argv, full):
    try:  # a failed edge voice stops here: there is no stand-in voice
        cmd_narrate(d, full)
    except EdgeFailed as e:
        print(f"{e}\nStopped: no narration was written.")
        return False
    return True


def flag(argv, name, what):
    if name in argv and argv.index(name) + 1 >= len(argv):
        raise SystemExit(f"{name} needs {what}")
    return argv[argv.index(name) + 1] if name in argv else None


def run_init(d, argv, full):
    cmd_init(d, flag(argv, "--theme", "a name or the path to a theme .css file"), flag(argv, "--style", "modern, hybrid or street"))
    return True


def run_lint(d, argv, full):
    return not [i for i in cmd_lint(d) if i["level"] == "FAIL"]


def run_stills(d, argv, full):
    cmd_stills(d, [float(x) for x in argv[3:]])
    return True


def run_package(d, argv, full):
    cmd_package(d, argv[3] if len(argv) > 3 else None, full)
    return True


def run_make(d, argv, full):
    if "--seen" in argv:
        from lv_draft_page import keep_seen

        keep_seen(d)
    return cmd_make(d, "--draft" in argv, flag(argv, "--approve", "who approved the draft, and their words"), full)


COMMANDS = {
    "make": run_make,
    "set": lambda d, argv, full: cmd_set(d, argv[3:]),
    "narrate": run_narrate,
    "init": run_init,
    "ingest": lambda d, argv, full: cmd_ingest(d, argv[3]) or True,
    "lang": lambda d, argv, full: cmd_lang(d, argv[3]) or True,
    "lint": run_lint,
    "stills": run_stills,
    "factcheck": lambda d, argv, full: not cmd_factcheck(d, load(d)),
    "render": lambda d, argv, full: cmd_render(d, full=full) or True,
    "qa": lambda d, argv, full: cmd_qa(d, full),
    "dub": lambda d, argv, full: cmd_dub(d, argv[3], full),
    "tracks": lambda d, argv, full: cmd_tracks(d) or True,
    "player": lambda d, argv, full: cmd_player(d, full) or True,
    "phone": lambda d, argv, full: cmd_phone(d) or True,
    "package": run_package,
}

HEAVY = {"make", "set", "lint", "stills", "render", "qa", "dub", "tracks", "player", "phone"}  # they start browsers or ffmpeg
LIGHT = {"set": "2"}  # cores of a heavy command that needs fewer than 4


def cores_of(argv):
    """An online voice only waits for its service: it held 4 cores for 20 minutes and used none."""
    online = argv[1] == "dub" and VOICES.get(argv[3] if len(argv) > 3 else "", "").startswith("edge:")
    return "1" if online else LIGHT.get(argv[1], "4")


GOVRUN = Path.home() / ".claude" / "scripts" / "govrun"


def under_core_budget(argv):
    """Run a heavy command again under the Mac's shared core budget; None when it already has cores or no limiter exists."""
    if argv[1] not in HEAVY or "GOVRUN_CORES" in os.environ or not GOVRUN.exists():
        return None
    return subprocess.call([GOVRUN, "--cores", cores_of(argv), "--max-wait", "1800", "--max-run", "7200", "--", sys.executable, *argv])


VENV = Path.home() / ".cache" / "video-creator" / "venv"


def main(argv):
    full = "--full" in argv  # every command takes it: ignore the scene cache and make everything again
    argv = [a for a in argv if a != "--full"]
    if argv[1:2] == ["themes"]:
        print(lv_theme.listing())
        return 0
    if argv[1:2] == ["theme"]:
        return lv_theme_new.main(argv[2:])
    if len(argv) < 3 or argv[1] not in COMMANDS:
        print(__doc__)
        return 2
    code = under_core_budget(argv + ["--full"] * full)
    if code is not None:
        return code
    try:
        return 0 if COMMANDS[argv[1]](argv[2], argv, full) else 1
    except StaleEngine as e:
        print(e)
        return 1


if __name__ == "__main__":
    if (VENV / "bin" / "python3").exists() and Path(sys.prefix) != VENV:  # setup.sh put the packages there: no caller has to set PATH
        os.environ["PATH"] = f"{VENV / 'bin'}:{os.environ['PATH']}"
        os.execv(VENV / "bin" / "python3", ["python3", *sys.argv])
    sys.exit(main(sys.argv))
