"""A duplicate repository name requires matching, approved evidence for that plan."""
from pathlib import Path

import pytest

from scripts.plan_board.collect import collect_plan_copy
from scripts.plan_board.discover import DiscoveredCopy
from scripts.plan_board.model import BoardSnapshot, LifecycleState, RepoInfo
from scripts.plan_board.test_discover_collect import _hardened_spec, _make_plan
from scripts.plan_board.test_waves import _plan, _snap, _wave_map
from scripts.plan_board.waves import compute_schedule, plan_key


def _placement(tmp_path: Path, case: str):
    root = str(tmp_path / "source")
    first, second = [str(tmp_path / name / "app") for name in ("work", "other")]
    roots = [first, str(tmp_path / "proofs/app")]
    touches = [first + "/src/view.py"]
    if case == "two":
        roots.append(second)
        touches.append(second + "/a.py")
    if case == "glob":
        touches = [first + "/src/*"]
    if case == "escape":
        touches = [first + "/../other.py"]
    if case == "mismatch":
        roots = [second]
    if case == "other-root":
        touches.append(second + "/b.py")
    item = {"id": "a", "touches": ", ".join(touches)}
    shell = {"writable_roots": roots}
    session = {"id": "s01", "items": ["a"], "dispatch": {"codex_shell": shell}}
    data = {"target_repos": ["app"], "items": [item], "sessions": [session]}
    spec = _hardened_spec(extra=data, stale=case == "stale")
    manifest = {**spec, "sessions": []} if case == "drift" else dict(spec)
    if case == "unstamped":
        manifest.pop("hardening")
    p = _make_plan(Path(root), "consumer", spec=spec, manifest_extra=manifest)
    copy = DiscoveredCopy(p.name, str(p), root, root, "source", None, True)
    plan, unsafe = collect_plan_copy(copy, str(p), {})
    assert not unsafe
    running = second if case == "namesake" else first
    other = _plan("in-progress", root=running, repo_id="app", state=LifecycleState.IN_FLIGHT)
    snap = _snap([plan, other], repos=[RepoInfo(first, "app"), RepoInfo(second, "app")])
    return plan_key(plan), compute_schedule(BoardSnapshot.from_dict(snap.to_dict()), repo_aliases={})


@pytest.mark.parametrize("case", ["agreed", "namesake"])
def test_approved_root_identifies_a_duplicate_name_without_losing_conflicts(tmp_path, case):
    key, schedule = _placement(tmp_path, case)
    assert key not in schedule.blocked
    assert _wave_map(schedule.waves)[key] == 2  # in-flight work still has priority


@pytest.mark.parametrize("case", ["two", "other-root", "glob", "escape", "mismatch", "drift", "unstamped", "stale"])
def test_no_guess_when_checkout_is_not_proven(tmp_path, case):
    key, schedule = _placement(tmp_path, case)
    assert key in (schedule.harden_unblock if case == "stale" else schedule.blocked)
    assert key not in _wave_map(schedule.waves)
