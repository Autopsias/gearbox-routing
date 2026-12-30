"""A private test copy under its own remote name (`git config cirun.remote`), for a repository whose merges stay on the Mac."""
import subprocess
import sys
from pathlib import Path

import pytest

import cirun
import cirun_init as I
import cirun_remote
from cirun_testkit import Env, sh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/plan-execute/scripts"))
import land_lane  # noqa: E402

URL = "https://github.com/acme/Widget.git"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


@pytest.fixture
def own(env):
    """The same repository, but its remote is `aws-tests`, closed for every push that is not cirun's."""
    sh(env.top, "git", "remote", "rename", "origin", "aws-tests")
    sh(env.top, "git", "config", "remote.aws-tests.pushurl", "DISABLED://only-cirun-pushes-here")
    sh(env.top, "git", "config", "cirun.remote", "aws-tests")
    env.gh_state({"visibility": "private"})
    return env


def test_a_run_uses_the_own_remote_and_cleans_up(own, capsys):
    own.pass_run()
    code, out, err = own.cirun(capsys, "--target", "default")
    assert (code, out["reason"], out["cleanup"]) == (0, "passed", "done"), err
    assert own.origin_refs() == [] and own.ledgers()[0]["remote_name"] == "aws-tests"


def test_no_other_tool_can_push_or_merge_there(own):
    cp = subprocess.run(["git", "push", "aws-tests", "main:x"], cwd=own.top, capture_output=True, text=True)
    assert cp.returncode != 0
    assert land_lane.pick_remote(land_lane._remotes(str(own.top), land_lane.run_git)) == (None, "push-disabled")


@pytest.mark.parametrize("visibility", ["public", "internal", ""])
def test_a_copy_that_is_not_private_gets_nothing(own, capsys, visibility):
    own.pass_run()
    own.gh_state({"visibility": visibility})
    code, out, err = own.cirun(capsys, "--target", "default")  # a clean tree: origin would send HEAD to a public ref
    assert (code, out["reason"], out["cleanup"]) == (75, "not_private", "not_needed"), err
    assert own.origin_refs() == []


def test_a_closed_origin_stays_closed(env, capsys):
    sh(env.top, "git", "config", "remote.origin.pushurl", "DISABLED://no")
    assert env.cirun(capsys, "--target", "default")[1]["reason"] == "ambiguous_remote"
    assert not cirun_remote._closed(str(env.top), "origin")


def test_doctor_reads_the_own_remote(own):
    assert I.default_branch(str(own.top)) == "main"
    rows = {name: status for status, name, _ in I.doctor(own.top)}
    assert (rows["targets valid"], rows["workflow on default branch"]) == ("ok", "ok")


@pytest.mark.parametrize("url", ["https://me:token@github.com/acme/Widget.git", "https://token@github.com/acme/Widget.git"])
def test_an_address_with_a_login_is_refused(own, capsys, url):
    sh(own.top, "git", "config", "remote.aws-tests.url", url)
    code, out, err = own.cirun(capsys)
    assert (code, out["reason"]) == (2, "ambiguous_remote") and "token" not in err


def test_an_ssh_address_is_no_login(own):
    sh(own.top, "git", "config", "remote.aws-tests.url", "ssh://git@github.com/acme/Widget.git")
    assert cirun_remote.destination(str(own.top)) == "acme/Widget"


def test_cleanup_waits_when_the_setting_leads_to_another_repository(own, capsys, monkeypatch):
    own.pass_run()
    monkeypatch.setattr(cirun, "delete_ref", lambda *a: False)
    assert own.cirun(capsys)[1]["cleanup"] == "pending" and len(own.origin_refs()) == 1
    monkeypatch.undo()
    monkeypatch.setenv("GOVRUN_STATE_DIR", str(own.state))
    rec = own.ledgers()[0]
    assert cirun_remote.still_leads_to(rec)
    sh(own.top, "git", "config", "remote.aws-tests.url", "https://github.com/acme/Other.git")
    assert not cirun_remote.still_leads_to(rec)
    sh(own.top, "git", "config", "--unset", "cirun.remote")
    assert not cirun_remote.still_leads_to(rec)
