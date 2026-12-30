"""Invariant matrix and named tests for Plan Board model, discovery, and collector."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from typing import Any
import uuid

import pytest

from scripts.plan_board import collect as cb
from scripts.plan_board.collect import collect_board
from scripts.plan_board.model import (
    BoardSnapshot,
    ConflictEdge,
    HardeningInfo,
    LandInfo,
    LifecycleState,
    PlanRecord,
    RepoInfo,
    WaveGroup,
    to_deterministic_json,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_PY = REPO_ROOT / "skills/plan-execute/scripts/run.py"


def _git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=False, env=env,
    )
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("init\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    return path


def _make_html(articles: dict[str, str]) -> str:
    blocks = []
    for aid, status in articles.items():
        blocks.append(
            f"<!-- ARTICLE:{aid}:BEGIN -->\n"
            f'<article id="{aid}" data-status="{status}" data-updated="2026-11-30">'
            f'<span class="pill status-{status}">{status}</span>'
            '<div class="notes-content"><span class="empty">No notes yet.</span></div>'
            "</article>\n"
            f"<!-- ARTICLE:{aid}:END -->"
        )
    return "<html><body>\n" + "\n".join(blocks) + "\n</body></html>\n"


def _write_json(path: Path, obj: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    return path


def _hardened_spec(
    title: str = "Demo",
    *,
    blockers: int = 0,
    recommend: bool = True,
    stale: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "title": title,
        "priority": "P1",
        "created": "2026-11-30",
        "items": [{"id": "i1", "touches": "scripts/a.py"}],
    }
    if extra:
        spec.update(extra)
    sha = cb._hardening_banner().compute_spec_hash(spec)
    if stale:
        sha = "0" * 64
    spec["hardening"] = {
        "timestamp": "2026-11-30T10:00:00Z",
        "blockers_remaining": blockers,
        "recommend_exit_now": recommend,
        "spec_sha256": sha,
        "mode": "quick",
    }
    return spec


def _make_plan(
    repo: Path,
    slug: str,
    *,
    sessions: list[str] | None = None,
    statuses: dict[str, str] | None = None,
    spec: dict[str, Any] | None = None,
    write_spec: bool = True,
    manifest_extra: dict[str, Any] | None = None,
) -> Path:
    pdir = repo / "_plans" / slug
    pdir.mkdir(parents=True, exist_ok=True)
    sids = sessions or ["s01"]
    manifest: dict[str, Any] = {
        "title": f"Plan {slug}",
        "sessions": [{"id": sid} for sid in sids],
        "items": [{"id": "item-1", "touches": "a.py"}],
    }
    if manifest_extra:
        manifest.update(manifest_extra)
    _write_json(pdir / "manifest.json", manifest)
    if write_spec:
        _write_json(pdir / "spec.json", spec if spec is not None else _hardened_spec(slug))
    html_map = dict(statuses or {sid: "TODO" for sid in sids})
    (pdir / "PLAN.html").write_text(_make_html(html_map), encoding="utf-8")
    return pdir


def _plan_state_dir(repo: Path, slug: str) -> Path:
    common = _git(repo, "rev-parse", "--git-common-dir")
    return (Path(common) if os.path.isabs(common) else (repo / common)).resolve() / "plan-state" / slug


def _collect_one(root: Path, cache: Path, slug: str, **kwargs: Any) -> tuple[BoardSnapshot, PlanRecord]:
    snap = collect_board([str(root)], cache_path=cache, **kwargs)
    matches = [p for p in snap.plans if p.slug == slug]
    assert len(matches) == 1, f"expected 1 plan {slug}, got {len(matches)}"
    return snap, matches[0]


# ---- Model round-trip & isolated loading ---------------------------------


def test_model_roundtrip_and_deterministic_json() -> None:
    minimal = PlanRecord(
        slug="p-min", plan_dir="/r/_plans/p-min",
        canonical_primary_repo_root="/r", repo_id="r",
        lifecycle_state=LifecycleState.UNHARDENED,
    )
    assert PlanRecord.from_dict(minimal.to_dict()) == minimal

    full = PlanRecord(
        slug="p-full", plan_dir="/r/.plan-worktrees/wt/_plans/p-full",
        canonical_primary_repo_root="/r", repo_id="alias-r",
        lifecycle_state=LifecycleState.IN_FLIGHT, title="Full",
        touches=["a.py", ["b.py"]], target_repos=["other"],
        depends_on_plans=["dep-1"], worktree_name="wt",
        primary_plan_dir="/r/_plans/p-full", isolated_worktree_path="/r/.plan-worktrees/wt",
        copy_paths=["/r/.plan-worktrees/wt/_plans/p-full", "/r/_plans/p-full"],
        harden_stale_warning=True,
        hardening=HardeningInfo(state="stale", source="spec", spec_sha256="a" * 64),
        land=LandInfo(state="parked", default_branch="main", has_land_record=True),
    )
    snap = BoardSnapshot(
        generated_at="2026-11-30T12:00:00Z",
        repos=[RepoInfo("/r", "alias-r", "/r/.git", True)],
        plans=[minimal, full],
        waves=[WaveGroup(1, "Wave 1", ["alias-r/p-full"], {"alias-r/p-full": ["waits"]})],
        conflicts=[ConflictEdge("a", "b", "file", "a.py", False)],
        diagnostics=["diag"],
    )
    rt = BoardSnapshot.from_dict(snap.to_dict())
    assert rt == snap
    assert to_deterministic_json(rt) == to_deterministic_json(snap)


def test_isolated_module_loading_does_not_mutate_sys() -> None:
    path_before = list(sys.path)
    mods_before = set(sys.modules)
    cb._MODS.clear()
    assert cb._dispatch().DONE_STATES == {"DONE", "WONTFIX", "DEFERRED"}
    assert hasattr(cb._article_block(), "read_all_statuses")
    assert hasattr(cb._hardening_banner(), "compute_spec_hash")
    assert sys.path == path_before
    assert set(sys.modules) - mods_before == set()


# ---- 7-state precedence matrix & edge cases ------------------------------


def test_seven_states_and_in_flight_precedence(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    _make_plan(repo, "p-ready", spec=_hardened_spec("ready"))
    _make_plan(repo, "p-unhardened", spec={"title": "u", "items": []})
    _make_plan(repo, "p-blocked", spec=_hardened_spec("b", blockers=1, recommend=False))
    _make_plan(repo, "p-stale", spec=_hardened_spec("s", stale=True))
    _make_plan(repo, "p-drift-inflight", statuses={"s01": "DOING"}, spec=_hardened_spec("d", stale=True))
    _make_plan(repo, "p-paused", sessions=["s01", "s02"], statuses={"s01": "DONE", "s02": "TODO"})
    p_halt = _make_plan(repo, "p-halt")
    _write_json(p_halt / "run_state.json", {"halt": {"set": True, "reason": "stop"}})
    _make_plan(repo, "p-repair", statuses={"s01": "DOING"})
    _write_json(_plan_state_dir(repo, "p-repair") / "land.json", {"state": "parked"})
    _make_plan(repo, "p-wontfix", sessions=["s01", "s02"], statuses={"s01": "WONTFIX", "s02": "DEFERRED"})

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by_slug = {p.slug: p for p in snap.plans}
    assert by_slug["p-ready"].lifecycle_state == LifecycleState.READY
    assert by_slug["p-unhardened"].lifecycle_state == LifecycleState.UNHARDENED
    assert by_slug["p-blocked"].lifecycle_state == LifecycleState.HARDEN_BLOCKED
    assert by_slug["p-stale"].lifecycle_state == LifecycleState.HARDEN_STALE
    assert by_slug["p-drift-inflight"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by_slug["p-drift-inflight"].harden_stale_warning is True
    assert by_slug["p-paused"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by_slug["p-halt"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by_slug["p-repair"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by_slug["p-wontfix"].lifecycle_state == LifecycleState.CLOSED


def test_all_terminal_land_finish_and_claim_matrix(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    # 1. Worktree claim + absent land.json -> NEEDS_CLOSEOUT
    p1 = _make_plan(repo, "p-claim-noland", statuses={"s01": "DONE"})
    _write_json(p1 / "_plan_worktree.json", {"branch": "plan/p-claim-noland", "path": "/wt/1"})

    # 2. Parked land.json + NO claim -> NEEDS_CLOSEOUT
    _make_plan(repo, "p-parked-noclaim", statuses={"s01": "DONE"})
    _write_json(_plan_state_dir(repo, "p-parked-noclaim") / "land.json", {"state": "parked"})

    # 3. Armed non-isolated plan with finish.json (no land.json): unfinished -> NEEDS_CLOSEOUT, finished -> CLOSED
    _make_plan(repo, "p-noniso-fin", statuses={"s01": "DONE"})
    fin_path = _plan_state_dir(repo, "p-noniso-fin") / "finish.json"
    _write_json(fin_path, {"mode": "apply"})

    # 4. landed_base without finish.json.finished_at -> NEEDS_CLOSEOUT
    _make_plan(repo, "p-landed-base", statuses={"s01": "DONE"})
    _write_json(_plan_state_dir(repo, "p-landed-base") / "land.json", {"state": "landed", "landed_base": "abc"})

    # 5. Unreadable land.json and unreadable finish.json -> NEEDS_CLOSEOUT with warning
    _make_plan(repo, "p-bad-land", statuses={"s01": "DONE"})
    (_plan_state_dir(repo, "p-bad-land") / "land.json").parent.mkdir(parents=True, exist_ok=True)
    (_plan_state_dir(repo, "p-bad-land") / "land.json").write_text("{bad", encoding="utf-8")
    _make_plan(repo, "p-bad-fin", statuses={"s01": "DONE"})
    (_plan_state_dir(repo, "p-bad-fin") / "finish.json").parent.mkdir(parents=True, exist_ok=True)
    (_plan_state_dir(repo, "p-bad-fin") / "finish.json").write_text("{bad", encoding="utf-8")

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["p-claim-noland"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert by["p-claim-noland"].isolated_worktree_path == "/wt/1"
    assert by["p-parked-noclaim"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert by["p-noniso-fin"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert by["p-landed-base"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert by["p-bad-land"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT and by["p-bad-land"].warnings
    assert by["p-bad-fin"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT and by["p-bad-fin"].warnings

    # Now set finished_at on p-noniso-fin and p-landed-base -> CLOSED
    _write_json(fin_path, {"mode": "apply", "finished_at": "2026-11-30T12:00:00Z"})
    _write_json(_plan_state_dir(repo, "p-landed-base") / "finish.json", {"finished_at": "2026-11-30T12:00:00Z"})
    snap2 = collect_board([str(tmp_path)], cache_path=cache)
    by2 = {p.slug: p for p in snap2.plans}
    assert by2["p-noniso-fin"].lifecycle_state == LifecycleState.CLOSED
    assert by2["p-landed-base"].lifecycle_state == LifecycleState.CLOSED


def test_claim_bak_fallback_unreadable_claim_and_retirement(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    # Corrupt claim + valid .bak -> recovers; backup-only .bak replacement invalidates cache
    p_bak = _make_plan(repo, "p-bak", statuses={"s01": "DONE"})
    (p_bak / "_plan_worktree.json").write_text("{corrupt", encoding="utf-8")
    _write_json(p_bak / "_plan_worktree.json.bak", {"branch": "plan/p-bak", "path": "/wt/old"})
    _, rec1 = _collect_one(tmp_path, cache, "p-bak")
    assert rec1.lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert rec1.isolated_worktree_path == "/wt/old"
    _write_json(p_bak / "_plan_worktree.json.bak", {"branch": "plan/p-bak", "path": "/wt/new", "retired": {"reason": "x"}})
    _, rec2 = _collect_one(tmp_path, cache, "p-bak")
    assert rec2.lifecycle_state == LifecycleState.CLOSED
    assert rec2.isolated_worktree_path == "/wt/new"

    # Unreadable claim with NO usable .bak -> NEEDS_CLOSEOUT EVEN when land=landed + finish.finished_at set
    p_unr = _make_plan(repo, "p-unr-claim", statuses={"s01": "DONE"})
    (p_unr / "_plan_worktree.json").write_text("{corrupt", encoding="utf-8")
    _write_json(_plan_state_dir(repo, "p-unr-claim") / "land.json", {"state": "landed"})
    _write_json(_plan_state_dir(repo, "p-unr-claim") / "finish.json", {"finished_at": "2026-11-30T12:00:00Z"})
    _, rec_unr = _collect_one(tmp_path, cache, "p-unr-claim")
    assert rec_unr.lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert rec_unr.warnings

    # Retirement via _plan_worktree.json, run_state.json, and worktree.json state=='abandoned'
    p_r1 = _make_plan(repo, "p-ret-wt", statuses={"s01": "TODO"})
    _write_json(p_r1 / "_plan_worktree.json", {"retired": {"reason": "done"}})
    p_r2 = _make_plan(repo, "p-ret-rs", statuses={"s01": "TODO"})
    _write_json(p_r2 / "run_state.json", {"retired": {"reason": "done"}})
    _make_plan(repo, "p-ret-abandoned", statuses={"s01": "TODO"})
    _write_json(_plan_state_dir(repo, "p-ret-abandoned") / "worktree.json", {"state": "abandoned"})
    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["p-ret-wt"].lifecycle_state == LifecycleState.CLOSED
    assert by["p-ret-rs"].lifecycle_state == LifecycleState.CLOSED
    assert by["p-ret-abandoned"].lifecycle_state == LifecycleState.CLOSED


def test_closed_plan_never_hashes_spec_and_session_only_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p_closed = _make_plan(repo, "p-closed", statuses={"s01": "TODO"})
    (p_closed / "CLOSEOUT.md").write_text("closed\n", encoding="utf-8")

    # Session-only counting: item-1 is DONE in PLAN.html, s01 is TODO -> 0/1 done
    _make_plan(repo, "p-items", sessions=["s01"], statuses={"s01": "TODO", "item-1": "DONE", "item-2": "DONE"})

    hb = cb._hardening_banner()
    calls: list[str] = []
    orig_hash = hb.compute_spec_hash

    def _spy(spec: dict[str, Any]) -> str:
        calls.append(str(spec.get("title")))
        return orig_hash(spec)

    monkeypatch.setattr(hb, "compute_spec_hash", _spy)
    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["p-closed"].lifecycle_state == LifecycleState.CLOSED
    assert "p-closed" not in calls
    assert by["p-items"].total_sessions == 1
    assert by["p-items"].done_sessions == 0
    assert list(by["p-items"].session_statuses.keys()) == ["s01"]


def test_repos_inventory_zero_plans_duplicate_basename_non_git_and_fixtures(tmp_path: Path) -> None:
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    repo_a = _init_git_repo(root_a / "api")
    _init_git_repo(root_b / "api")  # duplicate basename with ZERO plans
    _init_git_repo(root_a / "empty-repo")  # zero plans
    non_git = root_a / "your-vault"
    _make_plan(non_git, "ng-plan")
    _make_plan(repo_a, "real-plan")
    _make_plan(repo_a, "zz-fixture-plan")  # must be excluded
    _make_plan(root_a / "zz-excluded-repo", "hidden")  # must be excluded

    cfg = _write_json(tmp_path / "config.json", {"repo_aliases": {"your-vault": "example-notes"}})
    snap = collect_board([str(root_a), str(root_b)], config_path=cfg, cache_path=tmp_path / "cache.json")

    repo_ids = [r.repo_id for r in snap.repos]
    assert repo_ids.count("api") == 2
    assert "empty-repo" in repo_ids
    assert "example-notes" in repo_ids
    ng_repo = next(r for r in snap.repos if r.repo_id == "example-notes")
    assert ng_repo.is_git is False and ng_repo.common_dir is None
    slugs = {p.slug for p in snap.plans}
    assert slugs == {"ng-plan", "real-plan"}


# ---- Required named tests ------------------------------------------------


def test_hardening_summary_creation_and_deletion_invalidates_cache(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    pdir = _make_plan(repo, "p-sum", spec={"title": "sum", "items": []})

    _, r0 = _collect_one(tmp_path, cache, "p-sum")
    assert r0.lifecycle_state == LifecycleState.UNHARDENED

    # Partial/invalid summary -> stays UNHARDENED with warning, cache invalidated
    summary = pdir / "PLAN-HARDEN-SUMMARY.md"
    summary.write_text("# incomplete summary\nblockers_remaining: 0\n", encoding="utf-8")
    _, r1 = _collect_one(tmp_path, cache, "p-sum")
    assert r1.lifecycle_state == LifecycleState.UNHARDENED
    assert any("PLAN-HARDEN-SUMMARY.md" in w for w in r1.warnings)

    # Valid summary -> READY, cache invalidated
    summary.write_text("blockers_remaining: 0\nrecommend_exit_now: yes\n", encoding="utf-8")
    _, r2 = _collect_one(tmp_path, cache, "p-sum")
    assert r2.lifecycle_state == LifecycleState.READY

    # Deletion -> back to UNHARDENED, cache invalidated
    summary.unlink()
    _, r3 = _collect_one(tmp_path, cache, "p-sum")
    assert r3.lifecycle_state == LifecycleState.UNHARDENED


def test_registered_worktree_only_plan_under_excluded_directory(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    wt = repo / ".plan-worktrees" / "wt-only-plan"
    _git(repo, "worktree", "add", "-b", "plan/wt-only-plan", str(wt))
    _make_plan(wt, "wt-only-plan")

    _, rec = _collect_one(tmp_path, tmp_path / "cache.json", "wt-only-plan")
    assert rec.lifecycle_state == LifecycleState.READY
    assert rec.worktree_name == "wt-only-plan"
    assert rec.primary_plan_dir is None
    assert rec.plan_dir == os.path.realpath(wt / "_plans" / "wt-only-plan")


def test_running_worktree_beats_closed_primary(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    p_primary = _make_plan(repo, "shared-plan", statuses={"s01": "DONE"})
    wt = tmp_path / "linked-wt"
    _git(repo, "worktree", "add", "-b", "plan/shared-plan", str(wt))
    p_wt = _make_plan(wt, "shared-plan", statuses={"s01": "DOING"})

    _, rec = _collect_one(tmp_path, tmp_path / "cache.json", "shared-plan")
    assert rec.lifecycle_state == LifecycleState.IN_FLIGHT
    assert rec.plan_dir == os.path.realpath(p_wt)
    assert rec.worktree_name == "linked-wt"
    assert rec.primary_plan_dir == os.path.realpath(p_primary)
    assert len(rec.copy_paths) == 2


def test_primary_only_close_marker_closes_all_copies_and_survives_worktree_removal(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    slug = "three-copy-plan"
    p_primary = _make_plan(repo, slug, statuses={"s01": "TODO"})
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "add plan")
    wt1 = repo / ".plan-worktrees" / slug
    wt2 = tmp_path / "wt-two"
    _git(repo, "worktree", "add", "--lock", "-b", f"plan/{slug}", str(wt1))
    _git(repo, "worktree", "add", "-b", "plan/other-copy", str(wt2))

    # Isolation state in primary pointing at wt1 so `retire-plan` removes wt1 cleanly
    _write_json(p_primary / "_plan_worktree.json", {
        "plan_slug": slug, "repo_root": str(repo), "branch": f"plan/{slug}",
        "path": str(wt1), "base_ref": _git(repo, "rev-parse", "HEAD"),
        "default_branch": "main", "created_at": "2026-11-30T00:00:00Z",
    })
    # Make associated wt1 newer so a linked copy wins selection
    p_wt1 = wt1 / "_plans" / slug
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()
    os.utime(p_wt1 / "PLAN.html", (future, future))

    # Publish CLOSEOUT.md ONLY in primary_plan_dir
    marker = p_primary / "CLOSEOUT.md"
    marker.write_text("Closed in primary only.\n", encoding="utf-8")

    _, rec_before = _collect_one(tmp_path, cache, slug)
    assert rec_before.lifecycle_state == LifecycleState.CLOSED
    assert rec_before.primary_plan_dir == os.path.realpath(p_primary)
    assert rec_before.worktree_name == slug
    assert len(rec_before.copy_paths) == 3

    # Execute real `run.py retire-plan` against primary_plan_dir
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(
        [sys.executable, str(RUN_PY), "retire-plan", str(p_primary), "--reason", "closed on board"],
        capture_output=True, text=True, check=False, env=env,
    )
    assert proc.returncode == 0, f"retire-plan failed: {proc.stderr}\n{proc.stdout}"
    assert not wt1.exists()
    assert marker.is_file()

    _, rec_after = _collect_one(tmp_path, cache, slug)
    assert rec_after.lifecycle_state == LifecycleState.CLOSED
    assert len(rec_after.copy_paths) == 2


def test_sidecar_replacement_during_collection_cannot_poison_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    pdir = _make_plan(repo, "p-race", statuses={"s01": "TODO"})
    html_path = pdir / "PLAN.html"

    # Part A: same-size, same-mtime replacement invalidates cache
    _, r0 = _collect_one(tmp_path, cache, "p-race")
    assert r0.lifecycle_state == LifecycleState.READY
    st0 = os.stat(html_path)
    new_html = _make_html({"s01": "DONE"})
    assert len(new_html) == len(html_path.read_text(encoding="utf-8"))
    tmp_f = pdir / ".tmp-replace"
    tmp_f.write_text(new_html, encoding="utf-8")
    os.utime(tmp_f, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    os.replace(tmp_f, html_path)
    _, r1 = _collect_one(tmp_path, cache, "p-race")
    assert r1.lifecycle_state == LifecycleState.CLOSED

    # Part B: replace PLAN.html on BOTH reads -> stays uncached, warning, scheduling_unsafe=True
    pdir2 = _make_plan(repo, "p-race2", statuses={"s01": "TODO"})
    html2 = pdir2 / "PLAN.html"
    orig_read = cb._read_and_build_copy

    def _mutating_read(copy: Any, primary: str | None, *, now: datetime | None = None) -> PlanRecord:
        res = orig_read(copy, primary, now=now)
        if copy.slug == "p-race2":
            html2.write_text(_make_html({"s01": "TODO"}) + " ", encoding="utf-8")
        return res

    monkeypatch.setattr(cb, "_read_and_build_copy", _mutating_read)
    snap, r2 = _collect_one(tmp_path, cache, "p-race2")
    assert snap.scheduling_unsafe is True
    assert any("uncached" in w for w in r2.warnings)
    raw_cache = json.loads(cache.read_text(encoding="utf-8"))
    assert os.path.realpath(pdir2) not in raw_cache.get("entries", {})


def test_collector_relation_source_precedence(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    # 1. Explicit values in spec.json override manifest.json
    _make_plan(
        repo, "p-explicit",
        spec=_hardened_spec("e", extra={"target_repos": ["spec-repo"], "depends_on_plans": ["spec-dep"]}),
        manifest_extra={"target_repos": ["stale-repo"], "depends_on_plans": ["stale-dep"]},
    )
    # 2. Omissions in readable spec.json override stale manifest.json (result is None)
    _make_plan(
        repo, "p-omit",
        spec=_hardened_spec("o"),
        manifest_extra={"target_repos": ["stale-repo"], "depends_on_plans": ["stale-dep"]},
    )
    # 3. Absent spec.json falls back to manifest.json
    _make_plan(
        repo, "p-absent", write_spec=False,
        manifest_extra={"target_repos": ["m-repo"], "depends_on_plans": ["m-dep"]},
    )
    # 4. Unreadable spec.json emits diagnostic and blocks scheduling
    p_bad = _make_plan(
        repo, "p-unreadable", write_spec=False,
        manifest_extra={"target_repos": ["m-repo"], "depends_on_plans": ["m-dep"]},
    )
    (p_bad / "spec.json").write_text("{corrupt", encoding="utf-8")

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["p-explicit"].target_repos == ["spec-repo"]
    assert by["p-explicit"].depends_on_plans == ["spec-dep"]
    assert by["p-omit"].target_repos is None
    assert by["p-omit"].depends_on_plans is None
    assert by["p-absent"].target_repos == ["m-repo"]
    assert by["p-absent"].depends_on_plans == ["m-dep"]
    assert by["p-unreadable"].relations_unreadable is True
    assert by["p-unreadable"].target_repos is None
    assert snap.scheduling_unsafe is True
    assert any("p-unreadable" in d for d in snap.diagnostics)


def test_lock_owner_exit_invalidates_in_flight_without_file_edit(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    pdir = _make_plan(repo, "p-lock-exit")

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write_json(pdir / ".lock", {
            "pid": proc.pid,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "host": socket.gethostname(),
            "machine_id": uuid.getnode(),
        })
        _, r_live = _collect_one(tmp_path, cache, "p-lock-exit")
        assert r_live.lifecycle_state == LifecycleState.IN_FLIGHT
        assert r_live.lock_active is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # .lock file is untouched on disk, but owner PID has exited -> READY
    _, r_dead = _collect_one(tmp_path, cache, "p-lock-exit")
    assert r_dead.lifecycle_state == LifecycleState.READY
    assert r_dead.lock_active is False


def test_local_lock_ages_out_with_live_pid_and_unchanged_files(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p_local = _make_plan(repo, "p-local-age")
    p_foreign = _make_plan(repo, "p-foreign-age")
    t0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)

    _write_json(p_local / ".lock", {
        "pid": os.getpid(), "started_at": t0.isoformat(),
        "host": socket.gethostname(), "machine_id": uuid.getnode(),
    })
    _write_json(p_foreign / ".lock", {
        "pid": 999999, "started_at": t0.isoformat(),
        "host": "other-machine.local", "machine_id": uuid.getnode() ^ 1,
    })

    snap1 = collect_board([str(tmp_path)], cache_path=cache, now=t0 + timedelta(minutes=5))
    by1 = {p.slug: p for p in snap1.plans}
    assert by1["p-local-age"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by1["p-foreign-age"].lifecycle_state == LifecycleState.IN_FLIGHT

    # Advance past STALE_LOCK_SECONDS (3600s) with live PID and unchanged files
    snap2 = collect_board([str(tmp_path)], cache_path=cache, now=t0 + timedelta(seconds=3601))
    by2 = {p.slug: p for p in snap2.plans}
    assert by2["p-local-age"].lifecycle_state == LifecycleState.READY
    assert by2["p-local-age"].lock_active is False
    # Foreign-host lock is NEVER reclaimed locally
    assert by2["p-foreign-age"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by2["p-foreign-age"].lock_active is True


# ---- Rework regression tests (primary close/retire, halted done, bad JSON shapes) ----


def test_primary_retired_and_uncommitted_done_beat_newer_linked_worktree(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"
    p_ret_wt = _make_plan(repo, "p-ret-wt", statuses={"s01": "TODO"})
    p_ret_rs = _make_plan(repo, "p-ret-rs", statuses={"s01": "TODO"})
    p_done = _make_plan(repo, "p-done-uncommitted", statuses={"s01": "TODO"})
    _git(repo, "add", "_plans")
    _git(repo, "commit", "-m", "commit initial plans")

    # Primary PLAN.html updated to DONE (uncommitted) BEFORE linked worktree is created
    (p_done / "PLAN.html").write_text(_make_html({"s01": "DONE"}), encoding="utf-8")

    # Create a newer linked worktree carrying the committed TODO copies
    wt = tmp_path / "wt-stale"
    _git(repo, "worktree", "add", "-b", "plan/stale-copy", str(wt))
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()
    for slug in ("p-ret-wt", "p-ret-rs", "p-done-uncommitted"):
        os.utime(wt / "_plans" / slug / "PLAN.html", (future, future))

    # Warm cache first: p-ret-wt and p-ret-rs are READY, p-done-uncommitted is already CLOSED
    snap0 = collect_board([str(tmp_path)], cache_path=cache)
    by0 = {p.slug: p for p in snap0.plans}
    assert by0["p-ret-wt"].lifecycle_state == LifecycleState.READY
    assert by0["p-ret-rs"].lifecycle_state == LifecycleState.READY
    assert by0["p-done-uncommitted"].lifecycle_state == LifecycleState.CLOSED
    assert len(by0["p-done-uncommitted"].copy_paths) == 2

    # Write retired flags ONLY in primary sidecars -> must invalidate linked worktree cache and close
    _write_json(p_ret_wt / "_plan_worktree.json", {"retired": {"reason": "done"}})
    _write_json(p_ret_rs / "run_state.json", {"retired": {"reason": "done"}})
    snap1 = collect_board([str(tmp_path)], cache_path=cache)
    by1 = {p.slug: p for p in snap1.plans}
    assert by1["p-ret-wt"].lifecycle_state == LifecycleState.CLOSED
    assert len(by1["p-ret-wt"].copy_paths) == 2
    assert by1["p-ret-rs"].lifecycle_state == LifecycleState.CLOSED
    assert len(by1["p-ret-rs"].copy_paths) == 2

    # Removing primary retired sidecars invalidates cache back to READY
    (p_ret_wt / "_plan_worktree.json").unlink()
    (p_ret_rs / "run_state.json").unlink()
    snap2 = collect_board([str(tmp_path)], cache_path=cache)
    by2 = {p.slug: p for p in snap2.plans}
    assert by2["p-ret-wt"].lifecycle_state == LifecycleState.READY
    assert by2["p-ret-rs"].lifecycle_state == LifecycleState.READY


def test_halted_all_terminal_plan_is_in_flight_unless_closed_or_needs_closeout(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    p_halted = _make_plan(repo, "halted-done", statuses={"s01": "DONE"})
    _write_json(p_halted / "run_state.json", {"halt": {"set": True, "reason": "stop"}})

    p_parked_halt = _make_plan(repo, "halted-parked", statuses={"s01": "DONE"})
    _write_json(p_parked_halt / "run_state.json", {"halt": {"set": True, "reason": "stop"}})
    _write_json(_plan_state_dir(repo, "halted-parked") / "land.json", {"state": "parked"})

    p_closed_halt = _make_plan(repo, "halted-closed", statuses={"s01": "DONE"})
    _write_json(p_closed_halt / "run_state.json", {"halt": {"set": True, "reason": "stop"}})
    (p_closed_halt / "CLOSEOUT.md").write_text("closed\n", encoding="utf-8")

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    assert by["halted-done"].lifecycle_state == LifecycleState.IN_FLIGHT
    assert by["halted-done"].halt_set is True
    assert by["halted-parked"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert by["halted-parked"].halt_set is True
    assert by["halted-closed"].lifecycle_state == LifecycleState.CLOSED

    # Clearing halt.set transitions halted-done to CLOSED via cache invalidation
    _write_json(p_halted / "run_state.json", {"halt": {"set": False}})
    _, rec_after = _collect_one(tmp_path, cache, "halted-done")
    assert rec_after.lifecycle_state == LifecycleState.CLOSED
    assert rec_after.halt_set is False


def test_malformed_json_field_shapes_warn_without_crashing(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    cache = tmp_path / "cache.json"

    p_bad_spec = _make_plan(
        repo, "p-bad-spec-shapes",
        spec={"title": "x", "items": 5, "target_repos": "not-a-list", "depends_on_plans": 42},
    )
    _write_json(p_bad_spec / "run_state.json", {"halt": "not-an-object"})

    p_bad_manifest = _make_plan(repo, "p-bad-manifest-shapes", write_spec=False)
    _write_json(p_bad_manifest / "manifest.json", {"title": "y", "sessions": 3, "items": {"bad": True}})

    snap = collect_board([str(tmp_path)], cache_path=cache)
    by = {p.slug: p for p in snap.plans}
    r_spec = by["p-bad-spec-shapes"]
    assert r_spec.touches == []
    assert r_spec.target_repos is None
    assert r_spec.depends_on_plans is None
    assert r_spec.halt_set is False
    assert any("items" in w for w in r_spec.warnings)
    assert any("target_repos" in w for w in r_spec.warnings)
    assert any("depends_on_plans" in w for w in r_spec.warnings)
    assert any("halt" in w for w in r_spec.warnings)

    r_man = by["p-bad-manifest-shapes"]
    assert r_man.total_sessions == 0
    assert r_man.touches == []
    assert any("sessions" in w for w in r_man.warnings)
    assert any("items" in w for w in r_man.warnings)
