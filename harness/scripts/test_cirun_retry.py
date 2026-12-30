"""cirun tries again on a GitHub connection or login error, and records each error: about 2 minutes, 30 once the run exists (owner decisions)."""
import subprocess
from datetime import timedelta

import pytest

import cirun
import cirun_lib as L
from cirun_testkit import Env

NET = "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"
LOGIN = "HTTP 401: Bad credentials (https://api.github.com/)"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


@pytest.mark.parametrize("step", ["api", "workflow", "list", "view"])
def test_a_short_github_fault_does_not_send_the_run_to_the_mac(env, capsys, step):
    env.pass_run()
    env.gh_state({"fails": {step: [NET, LOGIN]}})
    code, out, err = env.cirun(capsys)
    assert (code, out["cleanup"]) == (0, "done") and err.count("next try in 15 s") == 2
    assert len(env.gh_state()["dispatches"]) == 1 and not env.gh_state().get("cancels")
    errors = env.ledgers()[0]["errors"]
    assert "error connecting to api.github.com" in errors[0] and "Bad credentials" in errors[1]  # the cause, not only the advice below it


def test_a_long_github_fault_still_ends_with_75_after_about_two_minutes(env, capsys):
    env.gh_state({"fails": {"api": [LOGIN] * 50}})
    t0 = env.clock.now()
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "auth")
    assert 105 <= (env.clock.now() - t0).total_seconds() <= 135
    assert len(env.ledgers()[0]["errors"]) == 9


def test_slow_failures_do_not_stretch_the_two_minutes(env, capsys, monkeypatch):
    """One failed call can take 30 s by itself: the limit is on the clock, not only on the count."""
    def slow(_st):
        env.clock.sleep(30)
        raise L.Fail(75, "network", "i/o timeout")
    monkeypatch.setattr(cirun, "_visibility", slow)
    t0 = env.clock.now()
    assert env.cirun(capsys)[1]["reason"] == "network"
    assert (env.clock.now() - t0).total_seconds() <= 180


def test_git_fetch_gets_the_same_tries(env, capsys, monkeypatch):
    real, seen = L.run, []

    def run(cmd, *a, **k):
        if cmd[:2] == ["git", "fetch"]:
            seen.append(1)
            if len(seen) < 3:
                return subprocess.CompletedProcess(cmd, 128, "fatal: unable to access: Could not resolve host: github.com", "")
        return real(cmd, *a, **k)
    monkeypatch.setattr(L, "run", run)
    env.pass_run()
    assert env.cirun(capsys)[0] == 0 and len(seen) == 3


def test_a_start_whose_answer_was_lost_is_found_and_not_started_twice(env, capsys):
    env.pass_run()
    env.gh_state({"fails": {"workflow": ["started: unexpected EOF"]}})
    code, out, _ = env.cirun(capsys)
    assert code == 0 and out["run_id"] and len(env.gh_state()["dispatches"]) == 1


def test_a_missing_gh_does_not_wait(env, capsys, monkeypatch):
    real = L.run

    def run(cmd, *args, **k):  # not an unlink of the fake: the CI machine has a real gh in /usr/bin
        if cmd[0] == "gh":
            raise FileNotFoundError("gh")
        return real(cmd, *args, **k)
    monkeypatch.setattr(L, "run", run)
    t0 = env.clock.now()
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], env.clock.now()) == (75, "auth", t0)


def test_the_record_keeps_what_refused_the_push_without_a_password(env, capsys):
    hook = env.top / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\necho 'PREPUSH VALIDATION FAILED for https://me:s3cret@github.com/a/b'\nexit 1\n")
    hook.chmod(0o755)
    assert env.cirun(capsys)[1]["reason"] == "push_refused"
    kept = " ".join(env.ledgers()[0]["errors"])
    assert "PREPUSH VALIDATION FAILED" in kept and "s3cret" not in kept


def test_a_run_that_exists_is_not_given_up_for_half_an_hour(env, capsys):
    """2026-12-27: six errors, given up at 11:01:38; the run had passed at 10:59:29."""
    env.pass_run()
    env.gh_state({"fails": {"view": [NET] * 100}})                       # 25 minutes
    assert env.cirun(capsys)[0] == 0
    assert not env.gh_state().get("cancels") and len(env.gh_state()["dispatches"]) == 1


def test_a_run_that_exists_is_given_up_after_half_an_hour(env, capsys):
    env.pass_run()
    env.gh_state({"fails": {"view": [NET] * 500}})
    t0 = env.clock.now()
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "network")
    assert 1780 <= (env.clock.now() - t0).total_seconds() <= 1900


def test_a_connection_lost_at_the_download_does_not_lose_the_result(env, capsys, monkeypatch):
    env.pass_run()
    real, back = L.run, []

    def run(cmd, *a, **k):
        if cmd[:3] == ["gh", "run", "download"]:
            back[:] = back or [env.clock.now() + timedelta(minutes=10)]
        if back and cmd[0] == "gh" and env.clock.now() < back[0]:
            return subprocess.CompletedProcess(cmd, 1, "", NET)
        return real(cmd, *a, **k)
    monkeypatch.setattr(L, "run", run)
    assert env.cirun(capsys)[0] == 0
