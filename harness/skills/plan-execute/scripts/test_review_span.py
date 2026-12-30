"""A split integration must keep the original review across the whole sequence."""

import json
from pathlib import Path

import llm_review_surface as surface
import pytest
import review_context as context
import review_scope as scope
from test_worktree import _repo
import verify_query
import worktree as wt


def _series():
    return {
        "plan_schema_version": 9,
        "sessions": [
            {"id": "a", "items": ["one"], "dispatch": {"parallel_group": "first", "isolation": "worktree"}},
            {"id": "part", "items": [], "dispatch": {"integrates_group": "first", "depends_on": ["a"]}},
            {"id": "b", "items": ["two"], "dispatch": {"parallel_group": "last", "isolation": "worktree",
                                                        "depends_on": ["part"]}},
            {"id": "end", "items": [], "review_from": "part",
             "dispatch": {"integrates_group": "last", "depends_on": ["b"]}},
        ],
        "items": [{"id": "one", "touches": "src/alpha.py"}, {"id": "two", "touches": "src/beta.py"}],
    }


def test_last_review_sees_both_batches_and_retries_keep_the_same_base(tmp_path, monkeypatch):
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root = _repo(tmp_path)
    plan = root / "_plans/fixture"
    plan.mkdir(parents=True)
    spec = _series()
    (plan / "manifest.json").write_text(json.dumps(spec))
    start = context.head_sha(root)
    for member, group, file, integration in (("a", "first", "alpha", "part"), ("b", "last", "beta", "end")):
        paths = wt.prepare_members(plan, spec, [member], project_root=root)
        (Path(paths[member]) / "src" / f"{file}.py").write_text("value = 2\n")
        wt.commit_member(plan, spec, member, "changed")
        if integration == "end":
            saved = (plan / "run_state.json").read_bytes()
            state = json.loads(saved)
            del state["session_base"]["part"]
            (plan / "run_state.json").write_text(json.dumps(state))
            before = context.head_sha(root)
            with pytest.raises(wt.WorktreeError, match="review_from"):
                wt.merge_group(plan, spec, group, integration_session=integration)
            assert context.head_sha(root) == before
            (plan / "run_state.json").write_bytes(saved)
        assert wt.merge_group(plan, spec, group, integration_session=integration)["status"] == "merged"
    assert wt.merge_group(plan, spec, "last", integration_session="end")["merged"] == []
    assert context.gate_env(plan, "end", str(root))[context.BASE_ENV] == start
    gate = {"kind": "skill", "name": "gate:adversarial-review", "skill": "adversarial-review"}
    assert verify_query.directive(plan, "end", gate)["review_base"] == start
    assert set(surface.diff_stat(str(root), start)) == {"src/alpha.py", "src/beta.py"}
    assert scope.preview(spec, "end")["declared_files"] == 2


@pytest.mark.parametrize("sid", ["a", "end", "not-a-session", None])
def test_combined_review_requires_an_earlier_integration(sid):
    spec = _series()
    spec["sessions"][-1]["review_from"] = sid
    with pytest.raises(ValueError, match="review_from"):
        scope.preview(spec, "end")
