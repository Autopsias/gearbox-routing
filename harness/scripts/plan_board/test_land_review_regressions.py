"""Regression tests for converged land-review findings across actions, reconcile, git_ops, discover, collect, and cache."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
from typing import Any

import pytest

from scripts.plan_board import collect as cb
from scripts.plan_board.actions import SafetyRefusalError, close_plan, supersede_plan
from scripts.plan_board.collect import collect_board
from scripts.plan_board.discover import discover_workspace
from scripts.plan_board.model import LifecycleState, PlanRecord
from scripts.plan_board.reconcile import reconcile_plan


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=False, env=_clean_env(),
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
    return proc


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "base.txt").write_text("line1\nline2\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "initial")
    return repo


def _make_html(articles: dict[str, str]) -> str:
    return "\n".join(
        f"<!-- ARTICLE:{aid}:BEGIN -->\n"
        f'<article id="{aid}" data-status="{st}" data-updated="2026-11-30">{st}</article>\n'
        f"<!-- ARTICLE:{aid}:END -->"
        for aid, st in articles.items()
    ) + "\n"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _plan_state_dir(repo: Path, slug: str) -> Path:
    cd = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    return cd / "plan-state" / slug


def _write_plan(
    repo: Path, slug: str, *, status: str = "DONE", land_state: str = "parked", commit_plan: bool = True,
) -> Path:
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    _write_json(plan_dir / "manifest.json", {"slug": slug, "title": slug, "sessions": [{"id": "s01"}]})
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": status}), encoding="utf-8")
    if commit_plan:
        _git(repo, "add", "_plans")
        _git(repo, "commit", "-m", f"add plan {slug}")
    if land_state:
        _write_json(_plan_state_dir(repo, slug) / "land.json", {"state": land_state})
    return plan_dir


def _collect_one(root: Path, cache: Path, slug: str) -> PlanRecord:
    snap = collect_board([str(root)], cache_path=cache)
    for p in snap.plans:
        if p.slug == slug:
            return p
    raise AssertionError(f"plan {slug} not found in {[p.slug for p in snap.plans]}")


def _merge_branch(repo: Path, branch: str, filename: str) -> None:
    _git(repo, "checkout", "-b", branch)
    (repo / filename).write_text(f"{filename} content\n", encoding="utf-8")
    _git(repo, "add", filename)
    _git(repo, "commit", "-m", f"work on {branch}")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", branch, "-m", f"merge {branch}")


def test_close_and_supersede_refuse_in_flight_live_lock_and_unfinished_without_force(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    slug = "running-plan"
    plan_dir = _write_plan(repo, slug, status="DOING", land_state="")
    _git(repo, "branch", f"plan/{slug}")
    _write_json(
        plan_dir / ".lock",
        {"pid": os.getpid(), "host": socket.gethostname(), "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    cache = tmp_path / "cache.json"
    rec = _collect_one(tmp_path, cache, slug)
    assert rec.lifecycle_state == LifecycleState.IN_FLIGHT
    assert rec.lock_active is True

    with pytest.raises(SafetyRefusalError, match="plan_in_flight"):
        close_plan(plan_dir, "try close", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError, match="live_lock_active"):
        supersede_plan(plan_dir, "next-plan", "try sup", roots=[str(tmp_path)], cache_path=cache)
    assert not (plan_dir / "CLOSEOUT.md").exists()
    assert not (plan_dir / "SUPERSEDED.md").exists()

    (plan_dir / ".lock").unlink()
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": "TODO"}), encoding="utf-8")
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "reset to TODO")
    _git(repo, "branch", "-f", f"plan/{slug}", "HEAD")
    with pytest.raises(SafetyRefusalError, match="unfinished_sessions"):
        close_plan(plan_dir, "try close todo", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError, match="unfinished_sessions"):
        supersede_plan(plan_dir, "next-plan", "try sup todo", roots=[str(tmp_path)], cache_path=cache)


def test_two_consecutive_closes_succeed_in_tracked_plans_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p1 = _write_plan(repo, "one")
    p2 = _write_plan(repo, "two")
    _merge_branch(repo, "plan/one", "one.txt")
    _merge_branch(repo, "plan/two", "two.txt")

    r1 = close_plan(p1, "close one", roots=[str(tmp_path)], cache_path=cache)
    assert Path(r1.marker_path).is_file()
    tmp_marker = p1 / ".CLOSEOUT.md.test123.tmp"
    tmp_marker.write_text("tmp\n", encoding="utf-8")
    r2 = close_plan(p2, "close two", roots=[str(tmp_path)], cache_path=cache)
    assert Path(r2.marker_path).is_file()
    tmp_marker.unlink()

    (p1 / "real-untracked.txt").write_text("dirty\n", encoding="utf-8")
    _write_plan(repo, "three", commit_plan=False)
    rec3 = reconcile_plan(_collect_one(tmp_path, cache, "three"), cache_path=cache, bypass_cache=True)
    assert rec3.dirty_worktrees

    # Untracked _plans/<slug>/ dir containing ONLY a Plan Board marker is clean (-uall)
    from scripts.plan_board._git_ops import worktree_status_dirty

    repo2 = _init_repo(tmp_path / "repo-uall")
    only_marker_dir = repo2 / "_plans" / "only-marker"
    only_marker_dir.mkdir(parents=True)
    (only_marker_dir / "CLOSEOUT.md").write_text("closed\n", encoding="utf-8")
    assert worktree_status_dirty(repo2) == (False, None)
    (only_marker_dir / "other.txt").write_text("extra\n", encoding="utf-8")
    dirty, detail = worktree_status_dirty(repo2)
    assert dirty is True and detail is not None and "other.txt" in detail


def test_close_merged_plan_ignores_unrelated_linked_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p1 = _write_plan(repo, "one")
    _merge_branch(repo, "plan/one", "one.txt")

    other_wt = tmp_path / "wt-other"
    _git(repo, "worktree", "add", "-b", "feature/other", str(other_wt), "main")
    (other_wt / "unrelated.txt").write_text("other work\n", encoding="utf-8")
    _git(other_wt, "add", "unrelated.txt")
    _git(other_wt, "commit", "-m", "unrelated commit")
    # Valid but empty {} or branch-only mismatched _plan_worktree.json must NOT associate an unrelated checkout
    _write_json(other_wt / "_plans" / "one" / "_plan_worktree.json", {})
    (other_wt / "dirty.txt").write_text("dirty\n", encoding="utf-8")

    rec = reconcile_plan(_collect_one(tmp_path, cache, "one"), cache_path=cache, bypass_cache=True)
    assert rec.classification == "merged_zombie"
    assert rec.integrated is True
    assert rec.dirty_worktrees == []

    _write_json(other_wt / "_plans" / "one" / "_plan_worktree.json", {"branch": "plan/one"})
    rec_br = reconcile_plan(_collect_one(tmp_path, cache, "one"), cache_path=cache, bypass_cache=True)
    assert rec_br.classification == "merged_zombie"
    assert rec_br.integrated is True
    assert rec_br.dirty_worktrees == []
    res = close_plan(p1, "merged cleanly", roots=[str(tmp_path)], cache_path=cache)
    assert Path(res.marker_path).is_file()


def test_partially_reverted_two_step_merge_is_not_integrated(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p_dir = _write_plan(repo, "two-step")
    orig_fork = _git(repo, "rev-parse", "HEAD").stdout.strip()

    _git(repo, "checkout", "-b", "plan/two-step")
    (repo / "partA.txt").write_text("part A\n", encoding="utf-8")
    _git(repo, "add", "partA.txt")
    _git(repo, "commit", "-m", "commit A")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "plan/two-step", "-m", "merge A")
    m1_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    _git(repo, "checkout", "plan/two-step")
    (repo / "partB.txt").write_text("part B\n", encoding="utf-8")
    _git(repo, "add", "partB.txt")
    _git(repo, "commit", "-m", "commit B")

    _git(repo, "checkout", "main")
    _git(repo, "revert", "--no-edit", "-m", "1", m1_sha)
    _git(repo, "merge", "--no-ff", "plan/two-step", "-m", "merge B")

    assert not (repo / "partA.txt").exists()
    assert (repo / "partB.txt").exists()

    rec_no_hint = reconcile_plan(_collect_one(tmp_path, cache, "two-step"), cache_path=cache, bypass_cache=True)
    assert rec_no_hint.integrated is False
    assert rec_no_hint.classification == "unmerged_parked"

    _write_json(p_dir / "_plan_worktree.json", {"base_sha": orig_fork})
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "record fork hint")
    rec_hint = reconcile_plan(_collect_one(tmp_path, cache, "two-step"), cache_path=cache, bypass_cache=True)
    assert rec_hint.integrated is False
    assert rec_hint.classification == "unmerged_parked"


def test_malformed_landed_base_and_finished_at_stay_needs_closeout(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    _write_plan(repo, "bad-land-base", land_state="")
    _write_json(_plan_state_dir(repo, "bad-land-base") / "land.json", {"state": "landed", "landed_base": None})

    _write_plan(repo, "bad-finish-bool", land_state="")
    _write_json(_plan_state_dir(repo, "bad-finish-bool") / "land.json", {"state": "landed", "landed_base": "main"})
    _write_json(_plan_state_dir(repo, "bad-finish-bool") / "finish.json", {"finished_at": True})

    _write_plan(repo, "bad-finish-blank", land_state="")
    _write_json(_plan_state_dir(repo, "bad-finish-blank") / "finish.json", {"finished_at": "   "})

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["bad-land-base"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert any("landed_base" in w for w in by["bad-land-base"].warnings)
    assert by["bad-finish-bool"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert any("finished_at" in w for w in by["bad-finish-bool"].warnings)
    assert by["bad-finish-blank"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert any("finished_at" in w for w in by["bad-finish-blank"].warnings)


def test_overlapping_roots_outer_then_inner_discovers_nested_repo(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    inner = outer / "a" / "b"
    nested_repo = _init_repo(inner / "myrepo")
    real_nested = os.path.realpath(nested_repo)

    repos_oi, _, _ = discover_workspace([str(outer), str(inner)])
    repos_io, _, _ = discover_workspace([str(inner), str(outer)])
    assert real_nested in {r.canonical_primary_repo_root for r in repos_oi}
    assert real_nested in {r.canonical_primary_repo_root for r in repos_io}


def test_fast_cache_detects_late_manifest_empty_wt_losing_run_state_and_mid_read_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.plan_board._io_cache import fast_meta_cache_path

    ws = tmp_path / "workspace"
    repo = _init_repo(ws / "repo")
    cache = tmp_path / "cache" / "board.json"
    _write_plan(repo, "plan-a", status="DONE", land_state="")

    late_dir = repo / "_plans" / "late"
    late_dir.mkdir(parents=True)

    empty_wt = ws / "wt-empty"
    _git(repo, "worktree", "add", "--detach", str(empty_wt), "HEAD~1")
    (empty_wt / "_plans").mkdir(parents=True, exist_ok=True)
    wt = ws / "wt-linked"
    _git(repo, "worktree", "add", "-b", "plan/wt", str(wt))
    losing_rs = wt / "_plans" / "plan-a" / "run_state.json"
    _write_json(losing_rs, {"halt": {"set": False}})

    snap0 = collect_board([str(ws)], cache_path=cache)
    assert sorted(p.slug for p in snap0.plans) == ["plan-a"]
    assert snap0.plans[0].lifecycle_state == LifecycleState.CLOSED
    assert fast_meta_cache_path(cache).is_file()

    _write_json(late_dir / "manifest.json", {"slug": "late", "title": "late", "sessions": [{"id": "s01"}]})
    (late_dir / "PLAN.html").write_text(_make_html({"s01": "TODO"}), encoding="utf-8")
    snap1 = collect_board([str(ws)], cache_path=cache)
    assert sorted(p.slug for p in snap1.plans) == ["late", "plan-a"]

    wt_new = empty_wt / "_plans" / "in-wt"
    wt_new.mkdir(parents=True)
    _write_json(wt_new / "manifest.json", {"slug": "in-wt", "title": "in-wt", "sessions": [{"id": "s01"}]})
    (wt_new / "PLAN.html").write_text(_make_html({"s01": "TODO"}), encoding="utf-8")
    snap2 = collect_board([str(ws)], cache_path=cache)
    assert sorted(p.slug for p in snap2.plans) == ["in-wt", "late", "plan-a"]

    _write_json(losing_rs, {"halt": {"set": True, "reason": "stop"}})
    snap3 = collect_board([str(ws)], cache_path=cache)
    assert {p.slug: p for p in snap3.plans}["plan-a"].lifecycle_state == LifecycleState.IN_FLIGHT

    cache2 = tmp_path / "cache2" / "board.json"
    orig_collect_copy = cb.collect_plan_copy
    fired = {"done": False}

    def _mutate_mid_read(copy: Any, primary_plan_dir: Any, cache_entries: Any, *, now: Any = None) -> Any:
        res = orig_collect_copy(copy, primary_plan_dir, cache_entries, now=now)
        if copy.slug == "late" and not fired["done"]:
            fired["done"] = True
            (late_dir / "PLAN.html").write_text(_make_html({"s01": "DONE"}), encoding="utf-8")
        return res

    monkeypatch.setattr(cb, "collect_plan_copy", _mutate_mid_read)
    snap_race = collect_board([str(ws)], cache_path=cache2)
    assert {p.slug: p for p in snap_race.plans}["late"].lifecycle_state == LifecycleState.UNHARDENED
    assert not fast_meta_cache_path(cache2).is_file()
    monkeypatch.setattr(cb, "collect_plan_copy", orig_collect_copy)
    snap_after = collect_board([str(ws)], cache_path=cache2)
    assert {p.slug: p for p in snap_after.plans}["late"].lifecycle_state == LifecycleState.CLOSED
    assert fast_meta_cache_path(cache2).is_file()


def test_partial_fast_forward_and_revert_without_fork_hint_is_not_integrated(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo-ff-rev")
    cache = tmp_path / "cache.json"
    _write_plan(repo, "ff-rev")

    _git(repo, "checkout", "-b", "plan/ff-rev")
    (repo / "fileA.txt").write_text("A\n", encoding="utf-8")
    _git(repo, "add", "fileA.txt")
    _git(repo, "commit", "-m", "commit A")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--ff-only", "plan/ff-rev")
    _git(repo, "revert", "--no-edit", "HEAD")

    _git(repo, "checkout", "plan/ff-rev")
    (repo / "fileB.txt").write_text("B\n", encoding="utf-8")
    _git(repo, "add", "fileB.txt")
    _git(repo, "commit", "-m", "commit B")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "plan/ff-rev", "-m", "merge B")

    assert not (repo / "fileA.txt").exists()
    assert (repo / "fileB.txt").exists()
    rec = reconcile_plan(_collect_one(tmp_path, cache, "ff-rev"), cache_path=cache, bypass_cache=True)
    assert rec.integrated is False
    assert rec.classification == "unmerged_parked"

    # Control: normal --no-ff merge with an unrelated commit on main verifies cleanly
    repo_ok = _init_repo(tmp_path / "repo-ok")
    _write_plan(repo_ok, "clean-plan")
    _git(repo_ok, "checkout", "-b", "plan/clean-plan")
    (repo_ok / "feat.txt").write_text("feat\n", encoding="utf-8")
    _git(repo_ok, "add", "feat.txt")
    _git(repo_ok, "commit", "-m", "feat")
    _git(repo_ok, "checkout", "main")
    (repo_ok / "unrelated.txt").write_text("u\n", encoding="utf-8")
    _git(repo_ok, "add", "unrelated.txt")
    _git(repo_ok, "commit", "-m", "unrelated on main")
    _git(repo_ok, "merge", "--no-ff", "plan/clean-plan", "-m", "merge clean")
    rec_ok = reconcile_plan(_collect_one(tmp_path, cache, "clean-plan"), cache_path=cache, bypass_cache=True)
    assert rec_ok.integrated is True
    assert rec_ok.classification == "merged_zombie"

    # Combined revert + unrelated edit in the same commit after partial fast-forward (no fork_hints)
    repo_comb = _init_repo(tmp_path / "repo-comb-rev")
    _write_plan(repo_comb, "comb-rev")
    _git(repo_comb, "checkout", "-b", "plan/comb-rev")
    (repo_comb / "a.txt").write_text("A\n", encoding="utf-8")
    _git(repo_comb, "add", "a.txt")
    _git(repo_comb, "commit", "-m", "commit A")
    _git(repo_comb, "checkout", "main")
    _git(repo_comb, "merge", "--ff-only", "plan/comb-rev")
    (repo_comb / "a.txt").unlink()
    (repo_comb / "unrelated.txt").write_text("U\n", encoding="utf-8")
    _git(repo_comb, "add", "-A")
    _git(repo_comb, "commit", "-m", "remove a.txt and add unrelated.txt")
    _git(repo_comb, "checkout", "plan/comb-rev")
    (repo_comb / "b.txt").write_text("B\n", encoding="utf-8")
    _git(repo_comb, "add", "b.txt")
    _git(repo_comb, "commit", "-m", "commit B")
    _git(repo_comb, "checkout", "main")
    _git(repo_comb, "merge", "--no-ff", "plan/comb-rev", "-m", "merge B")
    assert not (repo_comb / "a.txt").exists() and (repo_comb / "b.txt").exists()
    rec_comb = reconcile_plan(_collect_one(tmp_path, cache, "comb-rev"), cache_path=cache, bypass_cache=True)
    assert rec_comb.integrated is False
    assert rec_comb.classification == "unmerged_parked"


def test_live_lock_or_unstable_read_on_older_copy_refuses_close_and_supersede(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.plan_board import actions as pb_actions

    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    slug = "two-copy-lock"
    primary_plan = _write_plan(repo, slug)
    _merge_branch(repo, f"plan/{slug}", "feat.txt")

    wt = tmp_path / "wt-newer"
    _git(repo, "worktree", "add", "-b", f"copy/{slug}", str(wt), "main")
    wt_plan = wt / "_plans" / slug
    future = datetime.now(timezone.utc).timestamp() + 300.0
    os.utime(wt_plan / "PLAN.html", (future, future))

    # Older copy (primary) holds a live lock; newer copy (wt) has no lock
    _write_json(
        primary_plan / ".lock",
        {"pid": os.getpid(), "host": socket.gethostname(), "timestamp": datetime.now(timezone.utc).isoformat()},
    )
    with pytest.raises(SafetyRefusalError, match="live_lock_active"):
        close_plan(wt_plan, "close while older locked", roots=[str(tmp_path)], cache_path=cache)
    with pytest.raises(SafetyRefusalError, match="live_lock_active"):
        supersede_plan(wt_plan, "next", "sup while older locked", roots=[str(tmp_path)], cache_path=cache)
    assert not (primary_plan / "CLOSEOUT.md").exists()
    assert not (primary_plan / "SUPERSEDED.md").exists()

    # Unstable read on one copy also refuses without force
    (primary_plan / ".lock").unlink()
    orig_collect = pb_actions.collect_plan_copy

    def _unstable(copy: Any, primary_dir: Any, entries: Any, *, now: Any = None) -> Any:
        rec, _ = orig_collect(copy, primary_dir, entries, now=now)
        return rec, copy.is_primary

    monkeypatch.setattr(pb_actions, "collect_plan_copy", _unstable)
    with pytest.raises(SafetyRefusalError, match="unstable_sidecar_read"):
        close_plan(wt_plan, "close unstable", roots=[str(tmp_path)], cache_path=cache)


def test_fast_cache_pre_discovery_race_and_git_worktree_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.plan_board import discover as pb_discover

    repo = _init_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    new_dir = repo / "_plans" / "new-plan"
    new_dir.mkdir(parents=True)

    # Case A: manifest.json written after discovery returns and before build_fast_board_sigs runs
    orig_build = cb.build_fast_board_sigs
    injected = {"done": False}

    def _inject_before_sigs(*args: Any, **kwargs: Any) -> Any:
        if not injected["done"]:
            injected["done"] = True
            _write_json(new_dir / "manifest.json", {"slug": "new-plan", "title": "new", "sessions": [{"id": "s01"}]})
            (new_dir / "PLAN.html").write_text(_make_html({"s01": "TODO"}), encoding="utf-8")
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(cb, "build_fast_board_sigs", _inject_before_sigs)
    snap0 = collect_board([str(tmp_path)], cache_path=cache)
    assert [p.slug for p in snap0.plans] == []
    monkeypatch.setattr(cb, "build_fast_board_sigs", orig_build)
    snap1 = collect_board([str(tmp_path)], cache_path=cache)
    assert [p.slug for p in snap1.plans] == ["new-plan"]

    # Case B: empty linked worktree discovered via git worktree list fallback is watched
    empty_wt = tmp_path / "wt-fallback"
    _git(repo, "worktree", "add", "--detach", str(empty_wt), "HEAD")
    (empty_wt / "_plans").mkdir(parents=True, exist_ok=True)
    cache_fb = tmp_path / "cache-fb.json"
    monkeypatch.setattr(pb_discover, "_list_git_worktrees_pure_python", lambda _cd: None)
    snap_fb0 = collect_board([str(tmp_path)], cache_path=cache_fb)
    assert [p.slug for p in snap_fb0.plans] == ["new-plan"]

    fb_plan = empty_wt / "_plans" / "from-fallback"
    fb_plan.mkdir(parents=True)
    _write_json(fb_plan / "manifest.json", {"slug": "from-fallback", "title": "fb", "sessions": [{"id": "s01"}]})
    (fb_plan / "PLAN.html").write_text(_make_html({"s01": "TODO"}), encoding="utf-8")
    snap_fb1 = collect_board([str(tmp_path)], cache_path=cache_fb)
    assert sorted(p.slug for p in snap_fb1.plans) == ["from-fallback", "new-plan"]


def test_stale_unrelated_worktree_does_not_override_finished_primary(tmp_path: Path) -> None:
    from scripts.plan_board._io_cache import fast_meta_cache_path

    ws = tmp_path / "workspace"
    repo = _init_repo(ws / "repo")
    cache = tmp_path / "cache" / "board.json"
    slug = "plan-p"
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True)
    _write_json(plan_dir / "manifest.json", {"slug": slug, "title": slug, "sessions": [{"id": "s01"}, {"id": "s02"}]})
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": "DONE", "s02": "TODO"}), encoding="utf-8")
    # Tracked _verify_state / _shipping_state / run_state.json copied into unrelated worktrees must NOT override primary
    _write_json(plan_dir / "_verify_state" / "s01.json", {"ok": True})
    _write_json(plan_dir / "_shipping_state" / "s01.json", {"ok": True})
    _write_json(plan_dir / "run_state.json", {"halt": {"set": False}})
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "commit partial plan with tracked state")

    # Add an unrelated linked worktree on feature/x holding the stale partial PLAN.html + tracked state
    wt_unrel = ws / "wt-unrelated"
    _git(repo, "worktree", "add", "-b", "feature/x", str(wt_unrel), "main")

    # Finish s02 on main and merge plan/p cleanly
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": "DONE", "s02": "DONE"}), encoding="utf-8")
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "finish s02")
    _write_json(_plan_state_dir(repo, slug) / "land.json", {"state": "parked"})
    _merge_branch(repo, f"plan/{slug}", "done.txt")

    rec = _collect_one(ws, cache, slug)
    assert rec.lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert rec.worktree_name is None
    assert fast_meta_cache_path(cache).is_file()

    # Switching the linked worktree to plan/<slug> at the same commit invalidates warm fast cache -> IN_FLIGHT
    merged_tip = _git(repo, "rev-parse", f"plan/{slug}").stdout.strip()
    _git(wt_unrel, "checkout", "-B", f"plan/{slug}")
    rec_sw = _collect_one(ws, cache, slug)
    assert rec_sw.lifecycle_state == LifecycleState.IN_FLIGHT
    assert rec_sw.worktree_name == "wt-unrelated"

    # Switch back to feature/x and restore plan/<slug> so close_plan succeeds without --force
    _git(wt_unrel, "checkout", "feature/x")
    _git(repo, "branch", "-f", f"plan/{slug}", merged_tip)
    res = close_plan(plan_dir, "finished cleanly", roots=[str(ws)], cache_path=cache)
    assert Path(res.marker_path).is_file()


def test_close_and_supersede_refuse_when_runner_lock_acquired_during_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.plan_board import actions as pb_actions

    ws = tmp_path / "workspace"
    repo = _init_repo(ws / "repo")
    cache = tmp_path / "cache" / "board.json"
    slug = "toctou-lock"
    plan_dir = _write_plan(repo, slug)
    _merge_branch(repo, f"plan/{slug}", "feat.txt")

    orig_reconcile = pb_actions.reconcile_plan
    lock_file = plan_dir / ".lock"

    def _reconcile_with_runner_start(plan: Any, **kwargs: Any) -> Any:
        res = orig_reconcile(plan, **kwargs)
        _write_json(
            lock_file,
            {"pid": os.getpid(), "host": socket.gethostname(), "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        return res

    monkeypatch.setattr(pb_actions, "reconcile_plan", _reconcile_with_runner_start)
    with pytest.raises(SafetyRefusalError, match="live_lock_active"):
        close_plan(plan_dir, "race close", roots=[str(ws)], cache_path=cache)
    assert not (plan_dir / "CLOSEOUT.md").exists()
    assert lock_file.is_file()
    lock_file.unlink()

    with pytest.raises(SafetyRefusalError, match="live_lock_active"):
        supersede_plan(plan_dir, "next", "race sup", roots=[str(ws)], cache_path=cache)
    assert not (plan_dir / "SUPERSEDED.md").exists()
    assert lock_file.is_file()
    lock_file.unlink()

    # Contended stale .lock held via flock must raise SafetyRefusalError (never raw BlockingIOError/OSError)
    import fcntl

    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("**/.lock\n", encoding="utf-8")
    monkeypatch.setattr(pb_actions, "reconcile_plan", orig_reconcile)
    _write_json(lock_file, {"pid": 99999999, "host": socket.gethostname(), "started_at": "2020-01-01T00:00:00Z"})
    with open(lock_file, "r+b") as held_fh:
        fcntl.flock(held_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(SafetyRefusalError, match="live_lock_active"):
                close_plan(plan_dir, "contended stale lock", roots=[str(ws)], cache_path=cache)
        finally:
            fcntl.flock(held_fh.fileno(), fcntl.LOCK_UN)
    assert not (plan_dir / "CLOSEOUT.md").exists()


def test_unrelated_worktree_remote_head_branch_sidecar_cannot_authorize_closeout(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    repo = _init_repo(ws / "repo")
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    _git(repo, "remote", "set-head", "origin", "main")

    cache = tmp_path / "cache" / "board.json"
    p_dir = _write_plan(repo, "no-branch-plan")
    other_wt = ws / "wt-other"
    _git(repo, "worktree", "add", "-b", "feature/x", str(other_wt), "main")
    _write_json(other_wt / "_plans" / "no-branch-plan" / "_plan_worktree.json", {"branch": "refs/remotes/origin/HEAD"})

    rec = reconcile_plan(_collect_one(ws, cache, "no-branch-plan"), cache_path=cache, bypass_cache=True)
    assert rec.integrated is False
    assert rec.classification == "unmerged_parked"
    with pytest.raises(SafetyRefusalError):
        close_plan(p_dir, "must refuse", roots=[str(ws)], cache_path=cache)


def test_same_state_unrelated_worktree_with_newer_mtime_does_not_override_primary(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    repo = _init_repo(ws / "repo")
    cache = tmp_path / "cache" / "board.json"
    slug = "same-state-wt"
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True)
    _write_json(
        plan_dir / "manifest.json",
        {"slug": slug, "title": slug, "sessions": [{"id": "s01"}, {"id": "s02"}, {"id": "s03"}]},
    )
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": "DONE", "s02": "TODO", "s03": "TODO"}), encoding="utf-8")
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "commit s01 done")

    wt_unrel = ws / "wt-unrelated"
    _git(repo, "worktree", "add", "-b", "feature/unrelated", str(wt_unrel), "main")

    # Advance primary to 2/3 done (still IN_FLIGHT, same state as wt_unrel)
    (plan_dir / "PLAN.html").write_text(_make_html({"s01": "DONE", "s02": "DONE", "s03": "TODO"}), encoding="utf-8")
    # Make unrelated worktree copy newer (simulating a fresh checkout)
    future = datetime.now(timezone.utc).timestamp() + 300.0
    os.utime(wt_unrel / "_plans" / slug / "PLAN.html", (future, future))

    rec = _collect_one(ws, cache, slug)
    assert rec.lifecycle_state == LifecycleState.IN_FLIGHT
    assert rec.done_sessions == 2
    assert rec.plan_dir == os.path.realpath(plan_dir)
    assert rec.worktree_name is None
