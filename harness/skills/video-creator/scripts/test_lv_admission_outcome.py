"""A busy machine reads as undecided (exit 75), never as a pass and never as a code failure.

Each case runs a scratch pytest session that loads a copy of this folder's conftest.py, with a fake machine reading in place of the real one.
"""

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

SCRATCH_TEST = """
import time
import pytest
from lv_admission import Admission

LIMITS = {"min_cpu_free": 25, "min_free": 20, "cores": 1}


def make(read, left):
    return Admission(time.time() + left, LIMITS, govrun=GOVRUN, read=read, sleep=lambda s: None)


@pytest.fixture
def busy():  # 10% of the processor free, deadline already passed: the wait ends at once
    return make(lambda: (10, 40), -1)


@pytest.fixture
def idle():  # room: the step really runs
    return make(lambda: (99, 90), 60)


def test_engine_waits_for_a_busy_machine(busy):
    busy.run([PY, "-c", "pass"])


def test_engine_step_on_an_idle_machine(idle):
    assert idle.run([PY, "-c", f"import sys; sys.exit({CODE})"]).returncode == 0
"""


def run_session(tmp_path, select, code=0):
    shutil.copy(HERE / "conftest.py", tmp_path)
    shutil.copy(HERE / "lv_admission.py", tmp_path)
    govrun = tmp_path / "govrun"  # runs the launcher without the core queue: drops "--cores N --max-wait M --"
    govrun.write_text('#!/bin/sh\nshift 5\nexec "$@"\n')
    govrun.chmod(0o755)
    header = f"GOVRUN = {str(govrun)!r}\nPY = {sys.executable!r}\nCODE = {code}\n"
    (tmp_path / "test_scratch.py").write_text(header + SCRATCH_TEST)
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_scratch.py", "-k", select]
    p = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout + p.stderr


def test_a_busy_machine_is_undecided_not_failed_and_not_passed(tmp_path):
    rc, out = run_session(tmp_path, "busy")
    assert rc == 75, out
    assert "1 failed" in out and "INDETERMINATE" in out and "free processor 10% below 25%" in out


def test_control_an_idle_machine_runs_the_step_and_passes(tmp_path):
    rc, out = run_session(tmp_path, "idle")
    assert rc == 0 and "1 passed" in out, out


def test_control_an_idle_machine_still_fails_a_broken_engine_step(tmp_path):
    rc, out = run_session(tmp_path, "idle", code=3)
    assert rc == 1 and "1 failed" in out and "INDETERMINATE" not in out, out


def test_a_real_failure_beside_a_busy_wait_stays_a_failure(tmp_path):
    rc, out = run_session(tmp_path, "busy or idle", code=3)
    assert rc == 1 and "2 failed" in out and "INDETERMINATE" not in out, out


def test_a_failure_outside_video_folder_stays_a_failure(tmp_path):
    """A real failure in another folder must never be masked as exit 75 by video/'s conftest."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    video = tmp_path / "video"
    other = tmp_path / "other"
    video.mkdir()
    other.mkdir()
    shutil.copy(HERE / "conftest.py", video)
    shutil.copy(HERE / "lv_admission.py", video)
    (video / "test_busy.py").write_text(
        "from lv_admission import AdmissionTimeout\n"
        "def test_v():\n"
        "    raise AdmissionTimeout('free processor 10% below 25%')\n"
    )
    (other / "test_other.py").write_text("def test_o():\n    assert False\n")
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "."]
    p = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    out = p.stdout + p.stderr
    assert p.returncode == 1 and "2 failed" in out and "INDETERMINATE" not in out, out
