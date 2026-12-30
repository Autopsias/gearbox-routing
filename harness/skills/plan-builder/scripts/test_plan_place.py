import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import plan_place  # noqa: E402


def fake_orca(status, calls):
    replies = {"terminal": {"terminal": {"worktreeId": "r1::/m", "title": "Past bugs"}},
               "worktree": {"worktree": {"repoId": "r1", "displayName": "fix/old-branch", "workspaceStatus": status}},
               "repo": {"repos": [{"id": "r0", "displayName": "other"}, {"id": "r1", "displayName": "example-project"}]}}
    return lambda *a: calls.append(a) or replies[a[0]]


@pytest.mark.parametrize("status,sets", [("completed", 1), ("in-progress", 0)])
def test_names_project_workspace_and_tab(monkeypatch, tmp_path, status, sets):
    calls = []
    monkeypatch.setattr(plan_place, "orca", fake_orca(status, calls))
    (tmp_path / "run_state.json").write_text(json.dumps({"last_batch": {"orchestrator_terminal": "term_1"}}))
    assert plan_place.place(plan_place.handle_of(str(tmp_path))) == "In Orca: example-project > fix/old-branch > Past bugs"
    assert sum(c[:2] == ("worktree", "set") for c in calls) == sets


def test_a_plan_without_a_terminal_says_what_to_pass(tmp_path):
    (tmp_path / "run_state.json").write_text("{}")
    with pytest.raises(RuntimeError, match="orca agent launch"):
        plan_place.handle_of(str(tmp_path))
    assert plan_place.handle_of("term_9") == "term_9"
