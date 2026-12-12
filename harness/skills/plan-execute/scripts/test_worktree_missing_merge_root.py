"""Regression test for worktree.containment_report after plan worktree removal."""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import worktree as wt  # noqa: E402


def test_containment_report_handles_removed_plan_worktree(tmp_path: Path) -> None:
    """REGRESSION — `worktree-status` must not crash when `land-ack`
    already removed the isolated plan worktree (`merge_root`).
    """
    plan_dir = tmp_path / "plan"
    wt_dir = plan_dir / "_worktrees"
    wt_dir.mkdir(parents=True)
    missing_root = tmp_path / "gone-plan-worktree"
    (wt_dir / "pg-a.json").write_text(
        json.dumps({
            "group": "pg-a",
            "repo_root": str(tmp_path),
            "merge_root": str(missing_root),
            "base_ref": "HEAD",
            "baseline_dirty": ["foo.py"],
            "members": {},
        }),
        encoding="utf-8",
    )
    rep = wt.containment_report(plan_dir, {"sessions": []}, "pg-a")
    assert rep["merge_root_missing"] is True
    assert rep["stray"] == [] and rep["empty"] == []
    assert rep["baseline_dirty"] == ["foo.py"]
