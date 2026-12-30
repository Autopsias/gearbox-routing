"""The `fleet` command with a fake open, curl and python3 on the PATH: nothing real runs."""
import os
import subprocess
from pathlib import Path

import pytest

FLEET = Path(__file__).resolve().parent / "fleet"
ADDRESS = "127.0.0.1:8790/projects"


def run(tmp_path, *args, board_up=True):
    log = tmp_path / "opened"
    for name, body in (("open", 'echo "$@" >> "%s"' % log), ("curl", "exit %d" % (0 if board_up else 7)),
                       ("python3", "exit 0")):
        (tmp_path / name).write_text("#!/bin/sh\n%s\n" % body)
        (tmp_path / name).chmod(0o755)
    env = {"PATH": "%s%s/usr/bin:/bin" % (tmp_path, os.pathsep), "HOME": str(tmp_path)}
    done = subprocess.run(["bash", str(FLEET), *args], env=env, capture_output=True, text=True, timeout=30)
    return done, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("word", ["serve", "open", "ahoy"])
def test_an_ended_command_names_the_page_and_opens_nothing(tmp_path, word):
    done, opened = run(tmp_path, word)
    assert done.returncode == 0
    assert len(done.stdout.splitlines()) == 1 and ADDRESS in done.stdout
    assert opened == ""


def test_the_bare_command_opens_the_page(tmp_path):
    done, opened = run(tmp_path)
    assert done.returncode == 0 and ADDRESS in opened


def test_a_silent_board_is_named_and_nothing_opens(tmp_path):
    done, opened = run(tmp_path, board_up=False)
    assert done.returncode == 1 and "run-board" in done.stderr
    assert opened == ""
