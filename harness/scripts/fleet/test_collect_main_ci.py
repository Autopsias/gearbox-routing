"""collect_main_ci.py with gh stubbed — no network, no real repo touched."""

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_main_ci as cm  # noqa: E402
import snapshot  # noqa: E402


def run(wf, conclusion, day, rid=1):
    return {"workflowName": wf, "conclusion": conclusion, "createdAt": "2026-10-%02dT08:00:00Z" % day,
            "databaseId": rid}


# Newest first, as gh returns them.
PIPELINES = [run("Security Pipeline", "failure", 24, 9), run("Test Pipeline", "success", 24),
            run("Security Pipeline", "cancelled", 23), run("Security Pipeline", "failure", 22),
            run("Security Pipeline", "failure", 18), run("Security Pipeline", "success", 17),
            run("Test Pipeline", "failure", 16)]


def test_red_streak_dates_and_cancelled_runs_skipped():
    assert cm.red_workflows(PIPELINES) == [("Security Pipeline", "2026-10-18", "2026-10-17", 9)]


def test_green_latest_is_not_red_and_no_green_in_window_is_said():
    assert cm.red_workflows([run("ci", "success", 24), run("ci", "failure", 23)]) == []
    assert cm.red_workflows([run("ci", "failure", 24, 5), run("ci", "timed_out", 23)]) == [
        ("ci", "2026-10-23", None, 5)]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOLDS", str(tmp_path / "holds.ndjson"))  # never the real ledger
    monkeypatch.setattr(snapshot, "PREVIOUS_PATH", tmp_path / "no-previous.json")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return {"name": "example_app", "path": str(tmp_path)}


def test_red_repo_is_one_act_alert_that_the_schema_takes(repo, monkeypatch):
    monkeypatch.setattr(cm, "gh_runs", lambda path, branch: (PIPELINES, None))
    snap = snapshot.build({"repos": [repo]}, collectors=("collect_main_ci",))
    assert snap["collector_failures"] == []
    [a] = [a for a in snap["alerts"] if a["source"] == "main-ci"]
    assert a["severity"] == "act" and a["repo"] == "example_app"
    assert "Security Pipeline (red since 2026-10-18, last green 2026-10-17)" in a["text"]
    assert a["fix_command"].endswith("gh run view 9 --log-failed")


def test_unreadable_ci_is_an_info_alert_never_silence(repo, monkeypatch):
    monkeypatch.setattr(cm, "gh_runs", lambda path, branch: (None, "gh: not logged in"))
    [a] = cm.collect({"repos": [repo]})["alerts"]
    assert a["severity"] == "info" and "unknown" in a["text"] and "not logged in" in a["text"]


def test_not_a_checkout_and_green_repo_give_nothing(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "gh_runs", lambda path, branch: ([run("ci", "success", 24)], None))
    assert cm.collect({"repos": [repo, {"name": "gone", "path": str(tmp_path / "nope")}]}) == {"alerts": []}


def test_collector_is_registered():
    assert "collect_main_ci" in snapshot.COLLECTORS
