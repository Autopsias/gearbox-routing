"""Regression tests for the s02 review findings: gh flag order, signal-proof cleanup, unknown push state,
post-dispatch cancel, read-only status on the public path, a missing --repo. Same kit as test_cirun.py."""
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import cirun
import cirun_lib as L
from cirun_testkit import HERE, Env, sh


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def sha256(p):
    return subprocess.run(["shasum", "-a", "256", str(p)], capture_output=True, text=True, check=True).stdout.split()[0]


def test_gh_flag_order_is_checked_like_real_gh(env):
    sha = "a" * 40
    env.gh_state({"runs": {"1001": {"branch": "cirun/k/x", "sha": sha, "status": "queued", "url": "u"}}})
    old_order = ["gh", "run", "list", "-R", "-w", "cirun.yml", "acme/Widget", "-b", "cirun/k/x"]
    cp = subprocess.run([sys.executable, str(HERE / "cirun_fake_gh.py"), *old_order[1:]], capture_output=True, text=True, env=os.environ)
    assert cp.returncode != 0 and "invalid value for flag -R" in cp.stderr
    row = cirun.lookup_run("acme/Widget", "cirun/k/x", sha, "cirun.yml")   # new order: -R slug -w workflow
    assert row and row["databaseId"] == 1001


def test_sigterm_inside_delete_ref_still_finishes_cleanup_and_ledger(env, capsys, monkeypatch):
    env.pass_run()
    real = cirun.delete_ref

    def killed(top, ref, sha):
        os.kill(os.getpid(), signal.SIGTERM)
        return real(top, ref, sha)
    monkeypatch.setattr(cirun, "delete_ref", killed)
    code, out, _ = env.cirun(capsys)
    assert (code, out["cleanup"]) == (0, "done") and env.origin_refs() == []
    led = env.ledgers()[0]
    assert (led["status"], led["exit"], led["cleanup"]) == ("passed", 0, "done")


def test_unknown_push_state_is_cleanup_pending_not_not_needed(env, capsys, monkeypatch):
    hook = env.top / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    real = L.run

    def run(cmd, *a, **k):   # ls-remote cannot answer: the push result is unknown
        if cmd[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(cmd, 128, "", "network down")
        return real(cmd, *a, **k)
    monkeypatch.setattr(L, "run", run)
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "push_refused", "pending")
    assert env.ledgers()[0]["cleanup"] == "pending"


def test_failure_after_dispatch_cancels_the_run_before_the_ref_goes(env, capsys):
    env.gh_state({"view_fail": True})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "network", "done")
    assert env.gh_state()["cancels"] == [out["run_id"]] and env.origin_refs() == []


def test_failure_after_dispatch_keeps_the_ref_when_the_run_cannot_be_cancelled(env, capsys):
    env.gh_state({"view_fail": True, "cancel_fail": True})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "network", "pending")
    assert len(env.origin_refs()) == 1 and env.ledgers()[0]["cleanup"] == "pending"


def test_public_path_does_not_rewrite_the_index(env, capsys):
    env.gh_state({"visibility": "public"})
    env.pass_run()
    os.utime(env.top / "a.txt", (1_000_000_000, 1_000_000_000))     # stale stat data: a plain git status would refresh the index
    idx = Path(sh(env.top, "git", "rev-parse", "--path-format=absolute", "--git-path", "index"))
    before = sha256(idx)
    code, out, _ = env.cirun(capsys)
    assert code == 0 and out["sha"] == sh(env.top, "git", "rev-parse", "HEAD") and sha256(idx) == before


def test_missing_repo_path_is_exit_2_bad_input(env, capsys):
    code, out, err = env.cirun(capsys, "--repo", str(env.tmp / "nope"))
    assert (code, out["reason"]) == (2, "bad_input") and env.origin_refs() == []
    assert cirun.main(["--repo", str(env.tmp / "nope"), "--sweep"]) == 2 and "bad_input" in capsys.readouterr().err


def test_second_signal_while_the_first_is_handled_does_not_escape(env, capsys, monkeypatch):
    env.pass_run()
    state = {"hit": False}

    def interrupted(st, timeout):
        state["hit"] = True
        raise KeyboardInterrupt

    real_read = L.Ledger.read

    def read(self, attempt):   # the except handler reads the ledger first: a second signal lands right there
        if state.pop("hit", False):
            os.kill(os.getpid(), signal.SIGTERM)
        return real_read(self, attempt)
    monkeypatch.setattr(cirun, "wait", interrupted)
    monkeypatch.setattr(L.Ledger, "read", read)
    code, out, _ = env.cirun(capsys)   # an escaping Terminated would raise out of this call
    assert (code, out["reason"], out["cleanup"]) == (130, "interrupted", "done")
    assert env.origin_refs() == [] and env.gh_state()["cancels"] == [out["run_id"]]
    assert (env.ledgers()[0]["status"], env.ledgers()[0]["cleanup"]) == ("interrupted", "done")


def test_recycled_pid_is_not_killed_by_supersede(env, capsys):
    older = "20200101T000000Z-aaaaaa"
    proc = subprocess.Popen(["sleep", "60"])   # an unrelated process that now owns the pid a crashed attempt once had
    try:
        led = L.Ledger("acme/Widget", "recycle")
        led.dir.mkdir(parents=True, exist_ok=True)
        led._write(older, {"key": "recycle", "attempt": older, "repo": "acme/Widget", "toplevel": str(env.top), "status": "running",
                           "pid": proc.pid, "pid_start": "Mon Jan  1 00:00:00 2001", "sha": "e" * 40, "run_id": 555, "superseded_by": None,
                           "deadline": "2099-01-01T00:00:00Z"})
        env.pass_run()
        code, _, _ = env.cirun(capsys, "--key", "recycle")
        assert code == 0 and proc.poll() is None   # still running
        assert led.read(older)["superseded_by"] is None
    finally:
        proc.kill()
        proc.wait()
