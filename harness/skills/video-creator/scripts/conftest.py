"""Fixtures for the video-creator tests. The engine-driving tests share one admission with one deadline."""

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lv_admission import LVLOCK, VENV_PYTHON, Admission, AdmissionTimeout, lvlock_limits  # noqa: E402

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "lesson"
# One deadline for every wait in a run (free processor and memory, then cores). Measured in the s02 timing proof.
DEADLINE_SECONDS = float(os.environ.get("LV_TEST_ADMISSION_SECONDS", "900"))


EX_INDETERMINATE = 75  # EX_TEMPFAIL; scripts/session-quality-gate.sh and the gate registry's indeterminate_exit read it
_TAG = ("indeterminate", "admission-timeout")
_count = {"failed": 0, "busy": 0}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    rep = (yield).get_result()
    if rep.failed and call.excinfo is not None and call.excinfo.errisinstance(AdmissionTimeout):
        rep.user_properties.append(_TAG)  # user_properties reach the xdist controller; the exception class does not


def pytest_runtest_logreport(report):
    if report.failed:
        _count["failed"] += 1
        _count["busy"] += _TAG in report.user_properties


def pytest_sessionfinish(session, exitstatus):
    """A busy machine is undecided: when every failure is an admission timeout, exit 75, not 1. Any other failure keeps exit 1; never exit 0."""
    if (
        exitstatus == pytest.ExitCode.TESTS_FAILED
        and _count["busy"]
        and _count["busy"] == _count["failed"]
        and _count["busy"] == session.testsfailed
    ):
        session.exitstatus = EX_INDETERMINATE
        print(f"\nINDETERMINATE: {_count['busy']} engine test(s) waited out the admission deadline (machine busy); exit {EX_INDETERMINATE}, not a code failure", file=sys.stderr)


class Engine:
    """Runs lv.py steps of one lesson folder through the admission and keeps each step's result."""

    def __init__(self, admission, folder):
        self.admission, self.folder = admission, folder
        self.media = folder.parent / (folder.name + "-media")
        self.steps = [("init",), ("narrate",), ("dub", "es"), ("lint",), ("stills",), ("render",), ("qa",), ("player",), ("package", str(self.media))]
        self.results = {}

    def step(self, *args):
        key = " ".join(args)
        if key not in self.results:
            # An AdmissionTimeout propagates: the hook below turns a run whose only failures are those into exit 75.
            self.results[key] = self.admission.run([str(VENV_PYTHON), str(HERE / "lv.py"), args[0], str(self.folder), *args[1:]])
        return self.results[key]

    def through(self, name):
        """Run every step up to and including name (each once, in order); returns the result of name."""
        for args in self.steps:
            proc = self.step(*args)
            if args[0] == name:
                return proc
        raise KeyError(name)


@pytest.fixture(scope="session")
def admission():
    if not VENV_PYTHON.exists():
        pytest.skip(f"{VENV_PYTHON} is missing: the video engine is not set up on this machine")
    if not LVLOCK.exists():
        pytest.skip(f"{LVLOCK} is missing: no queue script to take the admission rules from")
    return Admission(time.time() + DEADLINE_SECONDS, lvlock_limits())


@pytest.fixture(scope="module")
def engine(admission, tmp_path_factory):
    folder = tmp_path_factory.mktemp("lesson")
    shutil.copytree(FIXTURE, folder, dirs_exist_ok=True)
    return Engine(admission, folder)
