"""The secret-path check screens the worktree the paths came from (PR 732 regression)."""

from __future__ import annotations

from pathlib import Path
import subprocess

import auto_hygiene as ah
import auto_land_guards as alg
import auto_policy as ap
import auto_policy_paths as app
import auto_triage as at
import pytest


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    """(plan dir in the MAIN checkout, linked worktree that alone holds `notes.txt -> .env`)."""
    main, tree = tmp_path / "main", tmp_path / "wt"
    plan = main / "_plans" / "p"
    plan.mkdir(parents=True)
    (plan / "manifest.json").write_text("{}\n")
    (main / "ok.md").write_text("x\n")
    _git(main, "init", "-q", "-b", "main")
    _git(main, "add", "-A")
    _git(main, "commit", "-qm", "init")
    _git(main, "worktree", "add", "-q", "-b", "wt", str(tree))
    (tree / ".env").write_text("SECRET=1\n")
    (tree / "notes.txt").symlink_to(".env")
    return plan, tree


def test_a_link_that_exists_only_in_the_session_worktree_is_refused(repo):
    plan, tree = repo
    assert ap.find_restricted_or_secret_paths(["ok.md", "notes.txt"], plan, tree=tree) == ["notes.txt"]
    rail = ap.classify_safety_rail("local_commit", {"plan_dir": str(plan), "tree": str(tree), "paths": ["notes.txt"]})
    assert (rail.allowed_auto, rail.rail) == (False, ap.RAIL_SECURITY_EGRESS_WAIVER)
    assert ap.classify_safety_rail("local_commit", {"plan_dir": str(plan), "tree": str(tree), "paths": ["ok.md"]}).allowed_auto


@pytest.mark.parametrize("dead", ["plan", "tree"])
def test_a_checkout_git_cannot_name_is_refused(repo, monkeypatch, dead):
    plan, tree = repo
    real, gone = app._git_stdout, plan if dead == "plan" else tree
    monkeypatch.setattr(app, "_git_stdout", lambda cwd, *a: None if a[-1] == "--show-toplevel" and cwd == gone else real(cwd, *a))
    assert app.resolve_root_context(plan, tree) is None
    assert ap.is_restricted_or_secret_path(["ok.md"], plan, tree=tree) is True


def test_the_auto_callers_screen_their_own_worktree(repo, monkeypatch):
    plan, tree = repo
    _git(tree, "add", "notes.txt")
    assert ah._inspect_auto_index(tree, plan)[2].startswith("refused: staged path hits restricted")
    monkeypatch.setattr(ah, "_check_budget_available", lambda *_a: (True, ""))
    _rail, refused = ah._preflight_hygiene(plan, tree, "s01", ["notes.txt"], "hygiene_commit")
    assert refused is not None and refused["status"] == "refused"
    stop = alg._check_restricted_paths(["notes.txt"], plan, tree)
    assert stop is not None and stop[0] == "auto-land-restricted-path"
    assert alg._check_restricted_paths(["ok.md"], plan, tree) is None
    monkeypatch.setattr(at, "_session_tree", lambda *_a: tree)
    out = at.write_pre_triage_telemetry(plan, "s01", {"evidence": ["notes.txt"]}, {"sessions": []})
    assert '"restricted_or_secret_hit": true' in out.read_text()


def test_a_removed_worktree_is_refused_not_read_as_the_checkout_around_it(repo):
    plan, _tree = repo
    gone = plan.parent.parent / "gone"
    assert ap.is_restricted_or_secret_path(["ok.md"], plan, tree=gone) is True
    gone.mkdir()   # the folder stays but is no worktree
    assert ap.is_restricted_or_secret_path(["ok.md"], plan, tree=gone) is True


def test_the_name_of_a_worktree_is_not_a_secret(repo):
    plan, _tree = repo
    tree = plan.parent.parent / ".plan-worktrees" / "secret-scan"
    _git(plan, "worktree", "add", "-q", "-b", "named", str(tree))
    (tree / "id_rsa").write_text("x\n")
    assert ap.find_restricted_or_secret_paths(["ok.md", str(tree / "ok.md"), "id_rsa"], plan, tree=tree) == ["id_rsa"]


def test_a_file_name_with_an_outer_space_is_refused(repo):
    plan, tree = repo
    (tree / "odd.txt ").symlink_to(".env")
    assert ap.is_restricted_or_secret_path(["odd.txt "], plan, tree=tree) is True


def test_a_worktree_inside_a_policy_folder_does_not_free_the_policy_file(repo):
    """Second review of PR 735: the name seen from the checkout AROUND the worktree still counts."""
    plan, outside = repo
    main = plan.parent.parent
    inner = main / ".claude"
    _git(main, "worktree", "add", "-q", "-b", "inner", str(inner))
    assert ap.find_restricted_or_secret_paths(["ok.md", "sensitive-paths.txt"], plan, tree=inner) == ["sensitive-paths.txt"]
    _git(main, "worktree", "remove", str(inner))
    inner.symlink_to(outside)
    assert ap.is_restricted_or_secret_path([str(inner / "sensitive-paths.txt")], plan) is True


@pytest.mark.parametrize("target", ["settings.local.json", "Settings.JSON", "private"])
def test_a_plan_record_link_to_a_settings_file_or_a_folder_is_refused(repo, target):
    plan, _tree = repo
    main = plan.parent.parent
    (main / "private").mkdir()
    (main / "private" / ".env").write_text("SECRET=1\n")
    (main / ("readme.txt" if target == "private" else target)).write_text("{}\n")
    assert alg._plan_record_has_secret(plan, main, "_plans/p/", []) is False
    (plan / "notes.txt").symlink_to(f"../../{target}")
    assert alg._plan_record_has_secret(plan, main, "_plans/p/", []) is True


def test_a_plan_record_link_must_stay_in_the_plan_folder(repo):
    plan, _tree = repo
    main = plan.parent.parent
    (plan / "a.md").write_text("a\n", encoding="utf-8")
    (plan / "b.md").symlink_to("a.md")
    assert alg._plan_record_has_secret(plan, main, "_plans/p/", []) is False
    (main / "plain.txt").write_text("x\n", encoding="utf-8")
    (main / "hop.pem").symlink_to("plain.txt")   # the last target has a harmless name
    (plan / "notes.txt").symlink_to("../../hop.pem")
    assert alg._plan_record_has_secret(plan, main, "_plans/p/", []) is True
