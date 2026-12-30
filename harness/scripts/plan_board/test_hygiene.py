"""Real-git hygiene tests for Plan Board reconciler and fail-closed actions (HYG-01)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import threading
from typing import Any

import pytest

from scripts.plan_board.actions import SafetyRefusalError, close_plan, supersede_plan
from scripts.plan_board.collect import collect_board
from scripts.plan_board.model import LifecycleState, PlanRecord
from scripts.plan_board.reconcile import reconcile_plan


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=False, env=_clean_env(),
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {args} failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
    return proc


def _init_repo(repo: Path, branch: str = "main") -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", branch)
    (repo / "base.txt").write_text("line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "initial")
    return repo


def _write_plan(
    repo: Path,
    slug: str,
    *,
    state: str = "parked",
    land_extra: dict[str, Any] | None = None,
    local_wt: dict[str, Any] | None = None,
    shared_wt: dict[str, Any] | None = None,
    commit_plan: bool = True,
) -> Path:
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    (plan_dir / "manifest.json").write_text(
        json.dumps({"slug": slug, "title": slug, "sessions": [{"id": "s01"}]}), encoding="utf-8",
    )
    (plan_dir / "PLAN.html").write_text(
        '<!-- ARTICLE:s01:BEGIN -->\n'
        '<article id="s01" data-status="DONE" data-updated="2026-11-30">DONE</article>\n'
        '<!-- ARTICLE:s01:END -->\n',
        encoding="utf-8",
    )
    if local_wt is not None:
        (plan_dir / "_plan_worktree.json").write_text(json.dumps(local_wt), encoding="utf-8")
    if commit_plan and (repo / ".git").exists():
        _git(repo, "add", "_plans")
        _git(repo, "commit", "-m", f"add plan {slug}")
    if (repo / ".git").exists() and (state or land_extra or shared_wt is not None):
        cd = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
        ps = cd / "plan-state" / slug
        ps.mkdir(parents=True, exist_ok=True)
        if state or land_extra:
            land = {"state": state, **(land_extra or {})}
            (ps / "land.json").write_text(json.dumps(land), encoding="utf-8")
        if shared_wt is not None:
            (ps / "worktree.json").write_text(json.dumps(shared_wt), encoding="utf-8")
    return plan_dir


def _collect_one(root: Path, cache: Path, slug: str) -> PlanRecord:
    snap = collect_board([str(root)], cache_path=cache)
    for p in snap.plans:
        if p.slug == slug:
            return p
    raise AssertionError(f"plan {slug} not found in {[p.slug for p in snap.plans]}")


def _make_two_commit_branch(repo: Path, branch: str, filename: str = "feat.txt") -> str:
    _git(repo, "checkout", "-b", branch)
    (repo / filename).write_text("step-1\n", encoding="utf-8")
    _git(repo, "add", filename)
    _git(repo, "commit", "-m", "p1")
    (repo / filename).write_text("step-1\nstep-2\n", encoding="utf-8")
    _git(repo, "add", filename)
    _git(repo, "commit", "-m", "p2")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "main")
    return sha


def _setup_isolated_worktree(repo: Path, slug: str, branch: str, wt_path: Path) -> None:
    base_sha = _git(repo, "rev-parse", "main").stdout.strip()
    cd = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    exclude = cd / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    prev = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if ".plan-worktrees/" not in prev:
        exclude.write_text(prev + "\n.plan-worktrees/\n", encoding="utf-8")
    _git(repo, "worktree", "add", str(wt_path), branch)
    state = {
        "plan_slug": slug,
        "branch": branch,
        "path": str(wt_path),
        "repo_root": str(repo),
        "base_ref": base_sha,
        "default_branch": "main",
        "created_at": "2026-11-30T00:00:00Z",
    }
    plan_dir = repo / "_plans" / slug
    (plan_dir / "_plan_worktree.json").write_text(json.dumps(state), encoding="utf-8")
    ps = cd / "plan-state" / slug
    ps.mkdir(parents=True, exist_ok=True)
    (ps / "worktree.json").write_text(json.dumps({**state, "state": "active"}), encoding="utf-8")
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", f"record worktree {slug}")


def test_reverted_regular_merge_refuses_close_and_supersede(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "reg-merge"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "merged_zombie" and rec.integrated is True

    _git(repo, "revert", "-m", "1", "--no-edit", "HEAD")
    rec_after = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec_after.classification == "unmerged_parked" and rec_after.integrated is False

    for fn in (
        lambda: close_plan(plan_dir, "done", roots=[str(tmp_path)], cache_path=cache),
        lambda: supersede_plan(plan_dir, "next-plan", "replaced", roots=[str(tmp_path)], cache_path=cache),
    ):
        with pytest.raises(SafetyRefusalError):
            fn()
    assert not (plan_dir / "CLOSEOUT.md").exists()
    assert not (plan_dir / "SUPERSEDED.md").exists()


def test_reverted_squash_refuses_close(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "sq-std"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--squash", f"plan/{slug}")
    _git(repo, "commit", "-m", "squash merge plan")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "merged_zombie" and rec.integrated is True

    _git(repo, "revert", "--no-edit", "HEAD")
    rec_rev = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec_rev.classification == "unmerged_parked" and rec_rev.integrated is False

    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "close reverted squash", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "next", "reverted", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir / "CLOSEOUT.md").exists() and not (plan_dir / "SUPERSEDED.md").exists()


def test_two_commit_squash_after_nearby_base_edit_and_conflict_squash(tmp_path: Path) -> None:
    # Part 1: clean nearby base edit + two-commit squash passes before revert, refuses after
    repo = _init_repo(tmp_path / "repo-nearby")
    slug = "sq-nearby"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _git(repo, "checkout", "-b", f"plan/{slug}")
    lines = (repo / "base.txt").read_text(encoding="utf-8").splitlines()
    lines[0] = "plan-edit-1"
    (repo / "base.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "commit", "-am", "p1")
    lines[1] = "plan-edit-2"
    (repo / "base.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "commit", "-am", "p2")
    _git(repo, "checkout", "main")
    m_lines = (repo / "base.txt").read_text(encoding="utf-8").splitlines()
    m_lines[7] = "main-nearby-edit"
    (repo / "base.txt").write_text("\n".join(m_lines) + "\n", encoding="utf-8")
    _git(repo, "commit", "-am", "main nearby edit")
    _git(repo, "merge", "--squash", f"plan/{slug}")
    _git(repo, "commit", "-m", "squash after nearby edit")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "merged_zombie" and rec.integrated is True

    _git(repo, "revert", "--no-edit", "HEAD")
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "after revert", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "s2", "after revert", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir / "CLOSEOUT.md").exists() and not (plan_dir / "SUPERSEDED.md").exists()

    # Part 2: manually-resolved conflict squash -> all historical proofs fail -> both refuse
    repo2 = _init_repo(tmp_path / "repo-conflict")
    slug2 = "sq-conflict"
    plan_dir2 = _write_plan(repo2, slug2)
    _git(repo2, "checkout", "-b", f"plan/{slug2}")
    (repo2 / "base.txt").write_text("plan-v1\n", encoding="utf-8")
    _git(repo2, "commit", "-am", "p1")
    (repo2 / "base.txt").write_text("plan-v2\n", encoding="utf-8")
    _git(repo2, "commit", "-am", "p2")
    _git(repo2, "checkout", "main")
    (repo2 / "base.txt").write_text("main-conflict\n", encoding="utf-8")
    _git(repo2, "commit", "-am", "main edit")
    squash_proc = _git(repo2, "merge", "--squash", f"plan/{slug2}", check=False)
    assert squash_proc.returncode == 1
    (repo2 / "base.txt").write_text("manual-resolution\n", encoding="utf-8")
    _git(repo2, "add", "base.txt")
    _git(repo2, "commit", "-m", "manual squash")

    rec2 = reconcile_plan(_collect_one(tmp_path, cache, slug2), cache_path=cache, bypass_cache=True)
    assert rec2.classification == "unmerged_parked" and rec2.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir2, "no", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir2, "p2", "no", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir2 / "CLOSEOUT.md").exists() and not (plan_dir2 / "SUPERSEDED.md").exists()


def test_land_json_explicit_base_remote_unresolved_and_conflicting(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare")
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    _git(repo, "checkout", "-b", "release")
    _git(repo, "push", "-u", "origin", "release")
    _git(repo, "checkout", "main")

    slug = "explicit-target"
    plan_dir = _write_plan(repo, slug, land_extra={"default_branch": "release", "remote": "origin"})
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    # Merge ONLY into fallback 'main' (NOT into origin/release)
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge main only")
    _git(repo, "push", "origin", "main")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "unmerged_parked" and rec.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "try", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "p2", "try", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir / "CLOSEOUT.md").exists() and not (plan_dir / "SUPERSEDED.md").exists()

    # Unresolved recorded target -> refuses
    cd = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    land_file = cd / "plan-state" / slug / "land.json"
    land_file.write_text(json.dumps({"state": "parked", "default_branch": "nonexistent", "remote": "origin"}), encoding="utf-8")
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "try", roots=[str(tmp_path)], cache_path=cache)

    # Conflicting default_branch vs legacy base_branch -> refuses
    land_file.write_text(json.dumps({"state": "parked", "default_branch": "main", "base_branch": "release"}), encoding="utf-8")
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "p2", "try", roots=[str(tmp_path)], cache_path=cache)


def test_detached_head_unmerged_and_tracked_edit_after_clean_cache(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "detached-cache"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    wt = tmp_path / "wt-detached"
    _setup_isolated_worktree(repo, slug, f"plan/{slug}", wt)

    # Warm cache while clean & merged
    rec_warm = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=False)
    assert rec_warm.classification == "merged_zombie" and rec_warm.integrated is True
    rec_hit = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=False)
    assert rec_hit.cached is True and rec_hit.integrated is True

    # Tracked edit after clean cache -> both actions MUST bypass cache and refuse
    (wt / "base.txt").write_text("dirty edit\n", encoding="utf-8")
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "dirty", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "next", "dirty", roots=[str(tmp_path)], cache_path=cache)
    _git(wt, "checkout", "--", "base.txt")

    # Detached-HEAD unmerged commit in a CLEAN worktree -> both actions refuse
    _git(wt, "checkout", "--detach", "HEAD")
    (wt / "orphan.txt").write_text("unmerged detached work\n", encoding="utf-8")
    _git(wt, "add", "orphan.txt")
    _git(wt, "commit", "-m", "detached unmerged")
    assert _git(wt, "status", "--porcelain").stdout.strip() == ""
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "detached", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "next", "detached", roots=[str(tmp_path)], cache_path=cache)


def test_supersede_refuses_unmerged_or_dirty_without_force(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "sup-guard"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")

    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "new-plan", "not merged", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir / "SUPERSEDED.md").exists()

    # Merge it, then dirty the primary tree -> still refused without force
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge")
    (repo / "base.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(SafetyRefusalError):
        supersede_plan(plan_dir, "new-plan", "dirty tree", roots=[str(tmp_path)], cache_path=cache)

    # With force=True -> allowed
    res = supersede_plan(plan_dir, "new-plan", "forced supersede", force=True, roots=[str(tmp_path)], cache_path=cache)
    assert res.forced is True and Path(res.marker_path).is_file()


def test_checked_out_plan_branch_as_head_and_non_git_repo(tmp_path: Path) -> None:
    # Checked-out plan branch as HEAD in a repo with distinct 'main'
    repo = _init_repo(tmp_path / "repo")
    slug = "head-plan"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "checkout", f"plan/{slug}")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "unmerged_parked" and rec.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "on plan head", roots=[str(tmp_path)], cache_path=cache)

    # Repo whose ONLY branch is plan/<slug> (no distinct base) -> refuses merged_zombie
    solo = _init_repo(tmp_path / "solo", branch=f"plan/{slug}")
    _write_plan(solo, slug)
    rec_solo = reconcile_plan(_collect_one(tmp_path / "solo", cache, slug), cache_path=cache, bypass_cache=True)
    assert rec_solo.classification == "unmerged_parked" and rec_solo.integrated is False

    # Non-git repo: display classification by age, actions refuse without force
    nongit = tmp_path / "nongit"
    ng_plan = _write_plan(nongit, "ng-plan", commit_plan=False)
    now = datetime.now(timezone.utc)
    rec_fresh = reconcile_plan(_collect_one(nongit, cache, "ng-plan"), cache_path=cache, now=now)
    assert rec_fresh.classification == "unmerged_parked" and "non_git_repo" in rec_fresh.notes
    rec_old = reconcile_plan(_collect_one(nongit, cache, "ng-plan"), cache_path=cache, now=now + timedelta(days=20))
    assert rec_old.classification == "stale_abandoned" and "non_git_repo" in rec_old.notes
    with pytest.raises(SafetyRefusalError):
        close_plan(ng_plan, "no force", roots=[str(nongit)], cache_path=cache)
    res_ng = close_plan(ng_plan, "forced", force=True, roots=[str(nongit)], cache_path=cache)
    assert Path(res_ng.marker_path).is_file()


def test_reconcile_ignores_inherited_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    decoy = _init_repo(tmp_path / "decoy")
    repo = _init_repo(tmp_path / "target")
    slug = "env-strip"
    _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge in target")

    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))
    rec = reconcile_plan(_collect_one(tmp_path / "target", cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "merged_zombie" and rec.integrated is True


def test_merged_default_ref_does_not_mask_recorded_unmerged_ref(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "dual-ref"
    plan_dir = _write_plan(repo, slug, land_extra={"branch": "feat/unmerged-recorded"})
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}", filename="a.txt")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge default ref")
    _make_two_commit_branch(repo, "feat/unmerged-recorded", filename="b.txt")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.classification == "unmerged_parked" and rec.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "masked?", roots=[str(tmp_path)], cache_path=cache)


def test_linked_worktree_without_primary_refuses_even_with_force(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "wt-only"
    wt = tmp_path / "wt-only-tree"
    _git(repo, "worktree", "add", "-b", f"plan/{slug}", str(wt))
    wt_plan = _write_plan(wt, slug)
    cache = tmp_path / "cache.json"

    for fn in (
        lambda: close_plan(wt_plan, "force close", force=True, roots=[str(tmp_path)], cache_path=cache),
        lambda: supersede_plan(wt_plan, "p2", "force sup", force=True, roots=[str(tmp_path)], cache_path=cache),
    ):
        with pytest.raises(SafetyRefusalError):
            fn()
    assert not (wt_plan / "CLOSEOUT.md").exists() and not (wt_plan / "SUPERSEDED.md").exists()


def test_three_copy_primary_only_publication_and_retire_plan_e2e(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo with spaces")
    slug = "three-copy"
    primary_plan = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    wt1 = repo / ".plan-worktrees" / slug
    _setup_isolated_worktree(repo, slug, f"plan/{slug}", wt1)
    wt2 = tmp_path / "extra linked wt"
    _git(repo, "worktree", "add", "-b", f"extra/{slug}", str(wt2), "main")

    # Linked copy action with isolation state ONLY in primary_plan_dir; note has quotes and leading '--'
    note = '--retire "now" safely'
    wt1_plan = wt1 / "_plans" / slug
    res = close_plan(wt1_plan, note, roots=[str(tmp_path)], cache_path=cache)
    assert Path(res.marker_path) == primary_plan / "CLOSEOUT.md"
    assert not (wt1_plan / "CLOSEOUT.md").exists()
    assert not (wt2 / "_plans" / slug / "CLOSEOUT.md").exists()
    assert "untracked" in res.marker_untracked_note.lower()
    assert res.retire_command is not None and res.retire_plan_dir == os.path.realpath(primary_plan)

    # Immediately CLOSED across all 3 copies via primary-only marker
    rec_before = _collect_one(tmp_path, cache, slug)
    assert rec_before.lifecycle_state == LifecycleState.CLOSED

    # Execute emitted retire-plan command from a completely different working directory
    other_cwd = tmp_path / "other cwd"
    other_cwd.mkdir()
    cmd_args = shlex.split(res.retire_command)
    proc = subprocess.run(cmd_args, cwd=str(other_cwd), capture_output=True, text=True, check=False, env=_clean_env())
    assert proc.returncode == 0, f"retire-plan failed: {proc.stderr}\n{proc.stdout}"
    assert not wt1.exists()

    # Still CLOSED after worktree deletion
    rec_after = _collect_one(tmp_path, cache, slug)
    assert rec_after.lifecycle_state == LifecycleState.CLOSED


def test_action_rejects_discovered_plan_child(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "path-check"
    plan_dir = _write_plan(repo, slug)
    child = plan_dir / "sessions"
    child.mkdir()
    (child / "manifest.json").write_text('{"slug":"child"}', encoding="utf-8")
    cache = tmp_path / "cache.json"

    with pytest.raises(SafetyRefusalError):
        close_plan(child, "child", force=True, roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir / ".." / slug, "traversal", force=True, roots=[str(tmp_path)], cache_path=cache)
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(SafetyRefusalError):
        supersede_plan(outside, "p2", "outside", force=True, roots=[str(tmp_path)], cache_path=cache)


def test_strict_idempotency_and_missing_branch_classification(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "idem-plan"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"

    # Missing branch classification (no plan/<slug> branch exists)
    now = datetime.now(timezone.utc)
    rec_recent = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True, now=now)
    assert rec_recent.classification == "unmerged_parked" and "missing_branch" in rec_recent.notes
    rec_stale = reconcile_plan(
        _collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True, now=now + timedelta(days=20),
    )
    assert rec_stale.classification == "stale_abandoned" and "missing_branch" in rec_stale.notes

    # First forced supersede publishes SUPERSEDED.md
    r1 = supersede_plan(plan_dir, "succ-1", "reason-1", force=True, roots=[str(tmp_path)], cache_path=cache)
    first_bytes = Path(r1.marker_path).read_bytes()

    # Exact match -> idempotent, byte-identical
    r2 = supersede_plan(plan_dir, "succ-1", "reason-1", roots=[str(tmp_path)], cache_path=cache)
    assert r2.idempotent is True
    assert Path(r1.marker_path).read_bytes() == first_bytes

    # Different reason, different successor, or different action -> refused EVEN with force=True
    for bad in (
        lambda: supersede_plan(plan_dir, "succ-1", "reason-2", force=True, roots=[str(tmp_path)], cache_path=cache),
        lambda: supersede_plan(plan_dir, "succ-2", "reason-1", force=True, roots=[str(tmp_path)], cache_path=cache),
        lambda: close_plan(plan_dir, "reason-1", force=True, roots=[str(tmp_path)], cache_path=cache),
    ):
        with pytest.raises(SafetyRefusalError):
            bad()
    assert Path(r1.marker_path).read_bytes() == first_bytes
    assert not (plan_dir / "CLOSEOUT.md").exists()


def test_concurrent_close_and_supersede_publish_one_marker(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "race-plan"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    barrier = threading.Barrier(2)

    def _run_close() -> str:
        barrier.wait()
        close_plan(plan_dir, "race close", roots=[str(tmp_path)], cache_path=cache)
        return "close"

    def _run_sup() -> str:
        barrier.wait()
        supersede_plan(plan_dir, "race-next", "race sup", roots=[str(tmp_path)], cache_path=cache)
        return "supersede"

    successes: list[str] = []
    refusals: list[Exception] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_run_close), pool.submit(_run_sup)]
        for fut in futs:
            try:
                successes.append(fut.result())
            except SafetyRefusalError as exc:
                refusals.append(exc)

    assert len(successes) == 1
    assert len(refusals) == 1
    markers = [p for p in (plan_dir / "CLOSEOUT.md", plan_dir / "SUPERSEDED.md") if p.exists()]
    assert len(markers) == 1


def test_incomplete_evidence_unavailable_fork_and_unresolvable_head(tmp_path: Path) -> None:
    # Fast-forward merge followed by another commit on main with no recorded base_ref
    repo = _init_repo(tmp_path / "repo-ff")
    slug = "ff-no-fork"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--ff-only", f"plan/{slug}")
    (repo / "extra.txt").write_text("later\n", encoding="utf-8")
    _git(repo, "add", "extra.txt")
    _git(repo, "commit", "-m", "later on main")

    rec = reconcile_plan(_collect_one(tmp_path / "repo-ff", cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.incomplete_evidence is True and rec.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "missing fork", roots=[str(tmp_path / "repo-ff")], cache_path=cache)

    # Unresolvable worktree HEAD (unborn orphan branch in associated worktree) -> incomplete evidence
    repo2 = _init_repo(tmp_path / "repo-unborn")
    slug2 = "unborn-wt"
    plan_dir2 = _write_plan(repo2, slug2)
    _make_two_commit_branch(repo2, f"plan/{slug2}")
    _git(repo2, "merge", "--no-ff", f"plan/{slug2}", "-m", "merge plan")
    wt = tmp_path / "wt-unborn"
    _setup_isolated_worktree(repo2, slug2, f"plan/{slug2}", wt)
    _git(wt, "checkout", "--orphan", "unborn-branch")
    _git(wt, "rm", "-rf", ".")

    rec2 = reconcile_plan(_collect_one(tmp_path / "repo-unborn", cache, slug2), cache_path=cache, bypass_cache=True)
    assert rec2.incomplete_evidence is True and rec2.integrated is False
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir2, "unborn", roots=[str(tmp_path / "repo-unborn")], cache_path=cache)


def test_deleted_recorded_branch_blocks_merged_default_ref(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "deleted-rec"
    plan_dir = _write_plan(repo, slug, land_extra={"branch": "feat/deleted-unmerged"})
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}", filename="a.txt")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge default ref")
    _make_two_commit_branch(repo, "feat/deleted-unmerged", filename="b.txt")
    _git(repo, "branch", "-D", "feat/deleted-unmerged")

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert not rec.integrated
    assert rec.classification != "merged_zombie"
    assert rec.incomplete_evidence is True
    assert rec.reasons
    assert any("unresolved_recorded_branch" in r for r in rec.reasons)

    for fn in (
        lambda: close_plan(plan_dir, "done", roots=[str(tmp_path)], cache_path=cache),
        lambda: supersede_plan(plan_dir, "next-plan", "replaced", roots=[str(tmp_path)], cache_path=cache),
    ):
        with pytest.raises(SafetyRefusalError):
            fn()
    assert not (plan_dir / "CLOSEOUT.md").exists()
    assert not (plan_dir / "SUPERSEDED.md").exists()


def test_rev_parse_probe_timeout_marks_incomplete_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.plan_board import _git_ops

    repo = _init_repo(tmp_path / "repo")
    slug = "probe-timeout"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    real_run_git = _git_ops.run_git

    def _timeout_on_plan_ref(r: Path | str, args: Any, **kwargs: Any) -> _git_ops.GitResult:
        if f"refs/heads/plan/{slug}^{{commit}}" in args:
            return _git_ops.GitResult(returncode=-1, stdout="", stderr="Command timed out")
        return real_run_git(r, args, **kwargs)

    monkeypatch.setattr(_git_ops, "run_git", _timeout_on_plan_ref)

    rec = reconcile_plan(_collect_one(tmp_path, cache, slug), cache_path=cache, bypass_cache=True)
    assert rec.incomplete_evidence is True
    assert rec.integrated is False
    assert rec.classification != "merged_zombie"
    assert any("branch_probe_failed" in r for r in rec.reasons)
    with pytest.raises(SafetyRefusalError):
        close_plan(plan_dir, "timeout", roots=[str(tmp_path)], cache_path=cache)


def test_close_plan_idempotent_with_unicode_line_separator_note(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "u2028-note"
    plan_dir = _write_plan(repo, slug)
    cache = tmp_path / "cache.json"
    note = "a\u2028b"

    r1 = close_plan(plan_dir, note, force=True, roots=[str(tmp_path)], cache_path=cache)
    assert r1.idempotent is False
    first_bytes = Path(r1.marker_path).read_bytes()

    r2 = close_plan(plan_dir, note, force=True, roots=[str(tmp_path)], cache_path=cache)
    assert r2.idempotent is True
    assert Path(r2.marker_path).read_bytes() == first_bytes


def test_plan_action_lock_shared_across_distinct_cache_paths(tmp_path: Path) -> None:
    from scripts.plan_board.actions import _plan_action_lock

    repo = _init_repo(tmp_path / "repo")
    slug = "shared-lock"
    plan_dir = _write_plan(repo, slug)
    _make_two_commit_branch(repo, f"plan/{slug}")
    _git(repo, "merge", "--no-ff", f"plan/{slug}", "-m", "merge plan")

    cache_a = tmp_path / "cache-a" / "board.json"
    cache_b = tmp_path / "cache-b" / "board.json"
    common_dir = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()

    started = threading.Event()
    finished = threading.Event()

    def _run_close_with_cache_b() -> None:
        started.set()
        try:
            close_plan(plan_dir, "done via cache B", roots=[str(tmp_path)], cache_path=cache_b)
        finally:
            finished.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with _plan_action_lock(str(plan_dir), common_dir=common_dir):
            fut = pool.submit(_run_close_with_cache_b)
            assert started.wait(timeout=5.0)
            assert not finished.wait(timeout=0.3)
            assert not (plan_dir / "CLOSEOUT.md").exists()

        assert finished.wait(timeout=10.0)
        fut.result(timeout=5.0)

    assert (plan_dir / "CLOSEOUT.md").is_file()
    status_lines = [
        line for line in _git(repo, "status", "--porcelain").stdout.splitlines()
        if "CLOSEOUT.md" not in line
    ]
    assert status_lines == []
    assert not cache_a.parent.exists()
