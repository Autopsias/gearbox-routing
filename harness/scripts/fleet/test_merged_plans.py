"""When a plan counts as finished and merged. A fake answers for gh and git."""
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merged_plans  # noqa: E402
import render  # noqa: E402
import snapshot  # noqa: E402

PR = {"number": 7, "mergedAt": "2026-12-01T10:00:00Z", "headRefOid": "abc"}
REAL_RUN = merged_plans.run


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One finished plan whose pull request 7 is merged. `answers` holds what each program prints; None is no answer."""
    folder = tmp_path / "_plans" / "p-1"
    folder.mkdir(parents=True)
    answers, asked = {"gh": json.dumps([PR]), "ls-remote": "", "for-each-ref": "abc", "merge-base": None}, []

    def run(cwd, *args):
        asked.append(args)
        return answers.get("gh" if args[0] == "gh" else args[1])
    monkeypatch.setattr(merged_plans, "run", run)

    def look(**more):
        out = {"repos": [{"name": "shop", "path": str(tmp_path)}], "plans": [{"repo": "shop", "plan": "p-1", "plan_dir": str(folder), "lifecycle": "active", "land": None,
               "sessions_by_status": {"DONE": ["s01"], "WONTFIX": ["s02"], "TODO": []}, **more}],
               "alerts": [{"repo": "shop", "plan": "p-1", "text": "parked"}, {"repo": "shop", "text": "red"}],
               "decisions": [{"repo": "shop", "plan": "p-1", "kind": "land_ack"}]}
        merged_plans.apply(out, tmp_path / "kept.json")
        return out
    given: Any = look
    given.answers, given.asked, given.folder = answers, asked, folder
    return given


def gone(out):
    left = [a["text"] for a in out["alerts"]]
    assert left in (["red"], ["parked", "red"]) and bool(out["decisions"]) == ("parked" in left)
    return left == ["red"]


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'if d["kind"] != "land_ack" or', 'if True or')
def test_a_merged_plan_leaves_the_alerts_and_its_question(world):
    out = world()
    assert gone(out) and out["plans"][0]["merged_pull_request"] == 7
    assert "plan/p-1" in world.asked[0] and "main" in world.asked[0]


def test_a_merged_plan_is_not_unfinished_on_projects(world):
    out = world(stale=True, next_action="land", blocked_sessions=[])
    assert render.plan_state(out["plans"][0]) == "done"
    assert (out["repos"][0]["active_count"], out["repos"][0]["stale_count"]) == (0, 0)


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'plan["merged_pull_request"] = number', 'plan["merged_pull_request"] = None if number else 7')
@pytest.mark.parametrize("program, says, left", [
    ("ls-remote", "abc\trefs/heads/plan/p-1", True), ("ls-remote", "fff\trefs/heads/plan/p-1", False), ("ls-remote", None, False),
    ("for-each-ref", "", True), ("for-each-ref", "fff", False), ("for-each-ref", None, False),
    ("gh", "[]", False), ("gh", None, False), ("gh", "no JSON", False)])
def test_each_part_of_the_rule_counts(world, program, says, left):
    world.answers[program] = says
    assert gone(world()) == left


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'said["number"] if inside else None', 'None if inside else said["number"]')
@pytest.mark.parametrize("local, left", [("pushed", True), ("behind", True), ("not pushed", False), ("another line", False)])
def test_a_local_commit_counts_by_its_content_and_not_by_its_date(world, tmp_path, monkeypatch, local, left):
    """In a real repository. Each commit is years older than the merge, as a commit is that waits while the pull request is open."""
    old = {**os.environ, "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True, text=True, env=old).stdout.strip()

    def commit(words):
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", words)
        return git("rev-parse", "HEAD")
    git("init", "-q", "-b", "plan/p-1")
    first, head = commit("one"), commit("two")
    if local == "not pushed":
        commit("three")
    elif local != "pushed":
        git("reset", "-q", "--soft", first)
        if local == "another line":
            commit("two, changed")
    world.answers["gh"] = json.dumps([{**PR, "headRefOid": head}])
    fake = merged_plans.run
    monkeypatch.setattr(merged_plans, "run", lambda cwd, *args: fake(cwd, *args) if args[0] == "gh" or args[1] == "ls-remote" else REAL_RUN(cwd, *args))
    assert gone(world()) == left


@pytest.mark.planted("scripts/fleet/merged_plans.py", '("active", "stale-lock") and candidate(p)', '("active", "stale-lock")')
@pytest.mark.parametrize("more", [{"sessions_by_status": {"DONE": ["s01"], "TODO": ["s02"]}}, {"sessions_by_status": None},
                                  {"land": {"state": "parked", "park_kind": "gate-on-box-verification"}}])
def test_open_work_keeps_the_plan(world, more):
    assert not gone(world(**more)) and not world.asked


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'return bool(held) or', 'return False or')
def test_a_recorded_on_box_hold_keeps_the_plan(world):
    (world.folder / "_verify_state").mkdir()
    (world.folder / "_verify_state" / "land.json").write_text(json.dumps({"on_box_hold": ["a check"]}), encoding="utf-8")
    assert not gone(world())


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'said = known.get(key) if now is None else now', 'said = now')
def test_the_last_yes_counts_only_while_github_gives_no_answer(world):
    assert gone(world())
    world.answers["gh"] = None
    assert gone(world()) and gone(world())
    world.answers["for-each-ref"] = "fff"                  # work that the pull request does not hold, seen on this Mac
    assert not gone(world())
    world.answers.update({"gh": "[]", "for-each-ref": ""})
    assert not gone(world())
    world.answers["gh"] = None
    assert not gone(world())                                          # the newest answer was a no


@pytest.mark.planted("scripts/fleet/merged_plans.py", '{**load(file), **fresh}', '{**fresh}')
def test_an_answer_that_another_run_stored_meanwhile_stays(world, tmp_path, monkeypatch):
    other, github = str(tmp_path) + "|plan/other|main", merged_plans.github

    def slow(*names):                                                 # the other run stores its answer while this one asks
        (tmp_path / "kept.json").write_text(json.dumps({other: {"number": 9, "head": "abc"}}), encoding="utf-8")
        return github(*names)
    monkeypatch.setattr(merged_plans, "github", slow)
    world()
    kept = merged_plans.load(tmp_path / "kept.json")
    assert kept[other]["number"] == 9 and sorted(v["number"] for v in kept.values()) == [7, 9]


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'made.get("branch")', 'made.get("name")')
def test_the_names_of_the_branches_come_from_the_plan(world):
    (world.folder / "_plan_worktree.json").write_text(json.dumps({"branch": "own/name", "default_branch": "origin/trunk"}), encoding="utf-8")
    world()
    assert "own/name" in world.asked[0] and "trunk" in world.asked[0]


def test_the_schema_knows_the_new_field():
    field = snapshot.load_schema()["$defs"]["plan"]["properties"]["merged_pull_request"]
    assert field["type"] == ["integer", "null"]


def local_merge(world, tmp_path, monkeypatch, case):
    """True when the plan leaves. In a real repository: your-vault merges on this Mac, so GitHub never has a merged pull request for it."""
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(words):
        git("commit", "-q", "--no-verify", "--allow-empty", "-m", words)
        return git("rev-parse", "HEAD")
    git("init", "-q", "-b", "master")
    first = commit("base")
    git("checkout", "-q", "-b", "plan/p-1")
    head = commit("the work")
    if case == "newer commit":
        commit("later work")
    git("checkout", "-q", "master")
    if case != "not merged":
        git("merge", "-q", "--ff-only", head)
    if case in ("branch gone", "not merged"):
        git("branch", "-q", "-D", "plan/p-1")
    if case == "only on the local main":
        git("remote", "add", "origin", "nowhere")
        git("update-ref", "refs/remotes/origin/master", first)
    if case != "no record":
        state = tmp_path / ".git" / "plan-state" / "p-1"
        state.mkdir(parents=True)
        (state / "land.json").write_text(json.dumps({"plan_head": head, "branch": "plan/p-1"}), encoding="utf-8")
    monkeypatch.setattr(merged_plans, "run", lambda cwd, *args: "[]" if args[0] == "gh" else REAL_RUN(cwd, *args))
    return gone(world())


@pytest.mark.parametrize("case", ["merged", "branch gone"])
def test_a_plan_merged_with_no_pull_request_leaves(world, tmp_path, monkeypatch, case):
    assert local_merge(world, tmp_path, monkeypatch, case)


@pytest.mark.planted("scripts/fleet/merged_plans.py", "for commit in (head, tip) if commit)", "for commit in (tip,) if commit)")
def test_a_deleted_branch_that_was_never_merged_stays(world, tmp_path, monkeypatch):
    assert not local_merge(world, tmp_path, monkeypatch, "not merged")


@pytest.mark.planted("scripts/fleet/merged_plans.py", "for commit in (head, tip) if commit)", "for commit in (head,) if commit)")
def test_a_commit_after_the_merge_keeps_the_plan(world, tmp_path, monkeypatch):
    assert not local_merge(world, tmp_path, monkeypatch, "newer commit")


@pytest.mark.planted("scripts/fleet/merged_plans.py", "if not isinstance(head, str) or not head or remotes is None", "if remotes is None")
def test_a_plan_with_no_recorded_commit_stays(world, tmp_path, monkeypatch):
    assert not local_merge(world, tmp_path, monkeypatch, "no record")


@pytest.mark.planted("scripts/fleet/merged_plans.py", 'if "origin" in remotes.split() else', 'if not remotes else')
def test_a_merge_that_nobody_pushed_keeps_the_plan(world, tmp_path, monkeypatch):
    assert not local_merge(world, tmp_path, monkeypatch, "only on the local main")
