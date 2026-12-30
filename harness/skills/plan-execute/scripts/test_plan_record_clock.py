"""The commit of a plan record: the wait in the test queue does not use up the time of the run."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_record as pr  # noqa: E402
from worktree import WorktreeError  # noqa: E402

ADMIT = ("python3 -c 'import json, os, time; "
         "json.dump({\"acquired_at\": time.time()}, open(os.environ[\"GOVRUN_ACQUIRED_FILE\"], \"w\"))'")


def _repo(tmp_path, *hook):
    def g(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    g("config", "core.hooksPath", str(tmp_path / "hooks"))
    (tmp_path / "hooks").mkdir()
    pre = tmp_path / "hooks" / "pre-commit"
    pre.write_text("\n".join(["#!/bin/sh", *hook, ""]))
    pre.chmod(0o755)
    (tmp_path / "f").write_text("x")
    g("add", "f")
    return tmp_path


def test_a_wait_in_the_queue_longer_than_the_limit_still_commits(tmp_path, monkeypatch):
    """2026-12-29: 11 of the 15 minutes were the wait, and the land stopped with a timeout."""
    monkeypatch.setattr(pr, "GIT_TIMEOUT", 3)
    assert pr._commit("m", _repo(tmp_path, "sleep 4", ADMIT))[0] == 0


@pytest.mark.parametrize("hook, stop", [((ADMIT, "sleep 60"), "timeout"), (("sleep 60",), "queue-wait")])
def test_a_commit_that_hangs_is_stopped_in_the_run_and_in_the_queue(tmp_path, monkeypatch, hook, stop):
    monkeypatch.setattr(pr, "GIT_TIMEOUT", 2)
    monkeypatch.setattr(pr, "QUEUE_WAIT", 4)
    repo = _repo(tmp_path, *hook)
    with pytest.raises(WorktreeError, match=stop):
        pr._commit("m", repo)
    assert subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=repo, check=False).returncode


def test_a_refusing_hook_keeps_its_exit_code_and_its_words(tmp_path):
    rc, _out, err = pr._commit("m", _repo(tmp_path, "echo no secrets here >&2", "exit 1"))
    assert rc == 1 and "no secrets here" in err
