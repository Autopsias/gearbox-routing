"""Regression tests for verify_skill waiver normalization, settled-batch lock release, and verify-run missing state."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import auto_policy as ap  # noqa: E402
import closeout_normalize as cn  # noqa: E402
import repo_verify as rv  # noqa: E402
import run_state_io as rsi  # noqa: E402
import verify as vfy  # noqa: E402


def test_repo_verify_text_names_waiver_field_and_matches_section_regex() -> None:
    rendered = rv.sb.render_repo_verify(".claude/skills/verify/SKILL.md")
    assert '"waiver":' in rendered
    assert 'never set `"result": "waiver"`' in rendered
    sample = f"body{rendered}\n## Implementation notes\nnotes\n"
    assert rv._SECTION.search(sample) is not None


def test_normalize_auto_fields_waiver_only_with_explicit_waiver(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)

    with_waiver = {"verify_skill": {"result": "waiver", "reason": "base leak", "waiver": "same on base abc123"}}
    warnings = cn.normalize_auto_fields(with_waiver, plan_dir)
    assert with_waiver["verify_skill"]["result"] == "fail"
    assert any("'waiver' -> 'fail'" in w for w in warnings)

    without_waiver = {"verify_skill": {"result": "waiver", "reason": "base leak"}}
    warnings2 = cn.normalize_auto_fields(without_waiver, plan_dir)
    assert without_waiver["verify_skill"]["result"] == "waiver"
    assert warnings2 == []


def test_release_lock_if_batch_settled_respects_parallel_siblings(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    rsi.acquire_lock(plan_dir)
    rsi.record_batch(plan_dir, ["s01", "s02"], "DISPATCHED")

    assert rsi.release_lock_if_batch_settled(plan_dir, {"s01": "DONE", "s02": "DOING"}) is False
    assert (plan_dir / ".lock").exists()

    assert rsi.release_lock_if_batch_settled(plan_dir, {"s01": "DONE", "s02": "BLOCKED"}) is False
    assert (plan_dir / ".lock").exists()

    assert rsi.release_lock_if_batch_settled(plan_dir, {"s01": "DONE", "s02": "DONE"}) is True
    assert not (plan_dir / ".lock").exists()


def test_verify_run_gate_missing_state_returns_error_not_attribute_error(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    out = vfy._run_gate(plan_dir, "s28", "gate:tests")
    assert out == {"action": "error", "message": "no verify state for s28"}
