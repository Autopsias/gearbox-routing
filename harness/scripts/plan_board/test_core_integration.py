"""End-to-end integration tests for pg-core (discover, collect, waves, hygiene, plan-builder relations)."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Any

from scripts.plan_board.actions import close_plan
from scripts.plan_board.collect import collect_board
from scripts.plan_board.model import LifecycleState
from scripts.plan_board.reconcile import reconcile_board, reconcile_plan
from scripts.plan_board.waves import compute_schedule, plan_key

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BUILDER_DIR = _REPO_ROOT / "skills" / "plan-builder" / "scripts"
_CLEAN_GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _load_builder_mod(name: str) -> ModuleType:
    if str(_BUILDER_DIR) not in sys.path:
        sys.path.insert(0, str(_BUILDER_DIR))
    spec = importlib.util.spec_from_file_location(f"_pg_core_it_{name}", _BUILDER_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=_CLEAN_GIT_ENV,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Plan Board Test")
    _git(repo, "config", "user.email", "plan-board@example.com")
    (repo / "README.md").write_text("# test repo\n", encoding="utf-8")
    (repo / ".gitignore").write_text("_plans/\n", encoding="utf-8")
    _git(repo, "add", "README.md", ".gitignore")
    _git(repo, "commit", "-m", "init")
    return repo


def _base_spec(
    title: str,
    *,
    touches: str = "src/app.py",
    depends_on_plans: list[str] | None = None,
    hardened: bool = True,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "title": title,
        "created": "2026-11-30",
        "categories": [{"key": "core", "label": "Core"}],
        "items": [
            {
                "id": "it-1",
                "title": "Implement change",
                "category": "core",
                "human_summary": "Implements the requested change.",
                "deliverable": touches,
                "touches": touches,
            },
        ],
        "sessions": [
            {
                "id": "s01",
                "title": "Build change",
                "model": "Sonnet",
                "effort": "medium",
                "items": ["it-1"],
                "prompt": "Implement and verify.",
                "dispatch": {"subagent_type": None, "depends_on": []},
            },
        ],
        "infographic": {"type": "phase-journey", "phases": [{"label": "Build", "sessions": ["s01"]}]},
    }
    if depends_on_plans is not None:
        spec["depends_on_plans"] = list(depends_on_plans)
    if hardened:
        hb = _load_builder_mod("hardening_banner")
        spec["hardening"] = {
            "timestamp": "2026-11-30T12:00:00Z",
            "mode": "quick",
            "blockers_remaining": 0,
            "recommend_exit_now": True,
            "hardenings_applied": 1,
            "verify_outcome": "CLEAN",
            "spec_sha256": hb.compute_spec_hash(spec),
        }
    return spec


def _build_plan_in_repo(
    repo: Path,
    slug: str,
    spec: dict[str, Any],
    *,
    roots: list[str] | None = None,
) -> Path:
    bp = _load_builder_mod("build_plan")
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    bp.build(copy.deepcopy(spec), plan_dir, project_root=repo, roots=roots)
    return plan_dir


def test_duplicate_basename_accepted_by_plan_builder_and_blocked_in_scheduler(tmp_path: Path) -> None:
    """s04/s02 integration: duplicate basename `api` accepts `api/custom-plan` in build_plan and blocks in waves."""
    root_a = tmp_path / "org-a"
    root_b = tmp_path / "org-b"
    repo_a = _init_git_repo(root_a / "api")
    repo_b = _init_git_repo(root_b / "api")
    repo_web = _init_git_repo(root_b / "web")
    roots = [str(root_a), str(root_b)]
    cfg = tmp_path / "no-config.json"
    cache = tmp_path / "cache.json"

    closed_dir = _build_plan_in_repo(repo_a, "custom-plan", _base_spec("Upstream closed plan"), roots=roots)
    (closed_dir / "CLOSEOUT.md").write_text("# Closed\n", encoding="utf-8")

    # 1) Same slug in the second `api` repo: plan-builder must NOT reject as self-dependency
    #    because `api` resolves to two repos under `roots`.
    _build_plan_in_repo(
        repo_b,
        "custom-plan",
        _base_spec("Second api plan", depends_on_plans=["api/custom-plan"]),
        roots=roots,
    )
    # 2) Separate dependent repo referencing `api/custom-plan`.
    _build_plan_in_repo(
        repo_web,
        "dependent-plan",
        _base_spec("Dependent web plan", depends_on_plans=["api/custom-plan"]),
        roots=roots,
    )

    snap = collect_board(roots=roots, config_path=cfg, cache_path=cache)
    sched = compute_schedule(snap, config_path=cfg)

    by_root_slug = {(p.canonical_primary_repo_root, p.slug): p for p in sched.snapshot.plans}
    closed_plan = by_root_slug[(os.path.realpath(repo_a), "custom-plan")]
    second_api_plan = by_root_slug[(os.path.realpath(repo_b), "custom-plan")]
    web_plan = by_root_slug[(os.path.realpath(repo_web), "dependent-plan")]

    assert closed_plan.lifecycle_state == LifecycleState.CLOSED
    assert second_api_plan.lifecycle_state == LifecycleState.READY
    assert web_plan.lifecycle_state == LifecycleState.READY
    assert sched.waves == []

    for dep_plan in (second_api_plan, web_plan):
        key = plan_key(dep_plan)
        assert key in sched.blocked
        assert any("ambiguous_dependency" in r for r in sched.blocked_reasons[key])
    assert any("ambiguous_dependency" in d for d in sched.diagnostics)


def test_collect_schedule_reconcile_close_unblocks_dependent_end_to_end(tmp_path: Path) -> None:
    """End-to-end collect -> schedule -> reconcile -> close -> re-schedule on a real temp git repo."""
    root = tmp_path / "workspace"
    repo = _init_git_repo(root / "demo")
    roots = [str(root)]
    cfg = tmp_path / "no-config.json"
    cache = tmp_path / "cache.json"

    # Create feature branch `plan/plan-a`, commit work, and merge it into `main`.
    _git(repo, "checkout", "-b", "plan/plan-a")
    (repo / "feature_a.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "feature_a.py")
    _git(repo, "commit", "-m", "feat: implement plan-a")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "plan/plan-a", "-m", "merge plan-a")

    # Build plan-a, mark its only session DONE, and leave an unclosed land sidecar -> NEEDS_CLOSEOUT.
    plan_a_dir = _build_plan_in_repo(repo, "plan-a", _base_spec("Plan A", touches="feature_a.py"), roots=roots)
    html_a = plan_a_dir / "PLAN.html"
    html_text = html_a.read_text(encoding="utf-8")
    assert 'data-status="TODO"' in html_text
    html_a.write_text(html_text.replace('data-status="TODO"', 'data-status="DONE"'), encoding="utf-8")
    plan_state_a = repo / ".git" / "plan-state" / "plan-a"
    plan_state_a.mkdir(parents=True, exist_ok=True)
    (plan_state_a / "land.json").write_text(
        json.dumps({"state": "awaiting_pr", "branch": "plan/plan-a", "default_branch": "main"}) + "\n",
        encoding="utf-8",
    )

    # Build plan-b depending on plan-a -> READY, initially blocked on plan-a.
    _build_plan_in_repo(
        repo,
        "plan-b",
        _base_spec("Plan B", touches="feature_b.py", depends_on_plans=["plan-a"]),
        roots=roots,
    )
    if _git(repo, "status", "--porcelain"):
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-m", "chore: commit plan-builder gitignore entries")

    snap1 = collect_board(roots=roots, config_path=cfg, cache_path=cache)
    sched1 = compute_schedule(snap1, config_path=cfg)
    plans1 = {p.slug: p for p in sched1.snapshot.plans}
    key_a = plan_key(plans1["plan-a"])
    key_b = plan_key(plans1["plan-b"])

    assert plans1["plan-a"].lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    assert plans1["plan-b"].lifecycle_state == LifecycleState.READY
    assert sched1.closeout == [key_a]
    assert sched1.blocked == [key_b]
    assert sched1.waves == []

    # Reconcile confirms plan-a is merged_zombie and integrated.
    rec_map = reconcile_board(snap1, cache_path=cache)
    assert os.path.realpath(plan_a_dir) in rec_map
    rec_a = reconcile_plan(plans1["plan-a"], cache_path=cache)
    assert rec_a.classification == "merged_zombie", f"reasons={rec_a.reasons} dirty={rec_a.dirty_worktrees}"
    assert rec_a.integrated is True

    # Close plan-a without force -> writes CLOSEOUT.md atomically.
    action = close_plan(plan_a_dir, "Merged to main", roots=roots, config_path=cfg, cache_path=cache)
    assert action.action == "close"
    assert action.forced is False
    assert Path(action.marker_path).is_file()

    # Re-collect + re-schedule -> plan-a is CLOSED and plan-b enters Wave 1.
    snap2 = collect_board(roots=roots, config_path=cfg, cache_path=cache)
    sched2 = compute_schedule(snap2, config_path=cfg)
    plans2 = {p.slug: p for p in sched2.snapshot.plans}

    assert plans2["plan-a"].lifecycle_state == LifecycleState.CLOSED
    assert sched2.closed == [key_a]
    assert sched2.blocked == []
    assert len(sched2.waves) == 1
    assert sched2.waves[0].wave_number == 1
    assert sched2.waves[0].plan_keys == [key_b]
