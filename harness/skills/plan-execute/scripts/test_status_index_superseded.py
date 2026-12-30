"""Tests for `_index_superseded` and `cmd_status` superseded detection."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import finish_notes
import run


def _write_minimal_plan(root: Path, slug: str) -> Path:
    plan_dir = root / "_plans" / slug
    plan_dir.mkdir(parents=True)
    (plan_dir / "manifest.json").write_text(
        json.dumps(
            {
                "plan_schema_version": 8,
                "title": "Sample plan",
                "items": [{"id": "item-1", "title": "Item 1"}],
                "sessions": [
                    {
                        "id": "s01",
                        "title": "Session 1",
                        "items": ["item-1"],
                        "task_class": "standard_build",
                        "dispatch": {"depends_on": []},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (plan_dir / "PLAN.html").write_text(
        '<article data-session="s01" data-status="TODO"></article>\n',
        encoding="utf-8",
    )
    (plan_dir / "run_state.json").write_text(
        json.dumps({"halt": {"set": False}, "last_batch": None}),
        encoding="utf-8",
    )
    return plan_dir


def test_index_superseded_detects_superseded_row(tmp_path):
    plan_dir = _write_minimal_plan(tmp_path, "old-plan-2026-12-12")
    superseded_line = (
        "- **[Old plan](_plans/old-plan-2026-12-12/PLAN.html)** · "
        "Superseded. Replaced by new-plan."
    )
    (tmp_path / "_plans_index.md").write_text(
        "# Active Plans\n"
        "- **[Active plan](_plans/active-plan-2026-12-14/PLAN.html)** · 3 sessions\n"
        f"{superseded_line}\n",
        encoding="utf-8",
    )
    assert finish_notes.index_superseded(plan_dir) == superseded_line


def test_index_superseded_returns_none_for_active_or_missing_index(tmp_path):
    plan_dir = _write_minimal_plan(tmp_path, "active-plan-2026-12-14")
    assert finish_notes.index_superseded(plan_dir) is None

    (tmp_path / "_plans_index.md").write_text(
        "- **[Active plan](_plans/active-plan-2026-12-14/PLAN.html)** · 3 sessions\n",
        encoding="utf-8",
    )
    assert finish_notes.index_superseded(plan_dir) is None


def test_cmd_status_includes_index_superseded(tmp_path, capsys):
    plan_dir = _write_minimal_plan(tmp_path, "old-plan-2026-12-12")
    superseded_line = (
        "- **[Old plan](_plans/old-plan-2026-12-12/PLAN.html)** · Superseded."
    )
    (tmp_path / "_plans_index.md").write_text(superseded_line + "\n", encoding="utf-8")

    run.cmd_status(plan_dir)
    payload = json.loads(capsys.readouterr().out)
    assert payload["index_superseded"] == superseded_line
