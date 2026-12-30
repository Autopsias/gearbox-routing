#!/usr/bin/env python3
"""--rebuild --preserve-state must not strand a running plan's verify or shipping
state (rebuild_drift_guard). Each refusal sits beside a control that builds.

Run: pytest skills/plan-builder/scripts/test_rebuild_drift_guard.py -q
"""
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_plan as bp  # noqa: E402
from test_route_at_dispatch_build import _spec  # noqa: E402


def _built(tmp_path):
    spec = _spec(s02={"model": None, "reasoning": None, "why_model": None})
    plan = tmp_path / "plan"
    bp.build(spec, plan)
    return spec, plan


def _digest(plan):
    return hashlib.sha256((plan / "manifest.json").read_bytes()).hexdigest()


def _changed(spec):
    s = copy.deepcopy(spec)
    s["sessions"][1]["dispatch"]["depends_on"] = []  # a real graph change
    return s


def _verify_state(plan, sid, digest, outcome=None):
    (plan / "_verify_state").mkdir(exist_ok=True)
    (plan / "_verify_state" / f"{sid}.json").write_text(
        json.dumps({"session_id": sid, "manifest_digest": digest, "outcome": outcome}))


def test_open_verify_state_refuses_manifest_change(tmp_path):
    spec, plan = _built(tmp_path)
    before = _digest(plan)
    _verify_state(plan, "s01", before)
    with pytest.raises(SystemExit) as e:
        bp.build(_changed(spec), plan, preserve_state=True)
    assert "_verify_state/s01.json" in str(e.value)
    assert _digest(plan) == before  # refused before any write


def test_same_manifest_rebuild_passes_with_open_state(tmp_path):
    spec, plan = _built(tmp_path)
    _verify_state(plan, "s01", _digest(plan))
    bp.build(spec, plan, preserve_state=True)  # control: no manifest change


@pytest.mark.parametrize("outcome,stale,archived", [
    ("passed", False, False), (None, True, False), (None, False, True)])
def test_passed_stale_or_archived_state_does_not_block(tmp_path, outcome, stale, archived):
    spec, plan = _built(tmp_path)
    digest = "0" * 64 if stale else _digest(plan)
    _verify_state(plan, "s01", digest, outcome)
    if archived:
        (plan / "_verify_state" / "s01.json").rename(plan / "_verify_state" / "s01.r1.json")
    bp.build(_changed(spec), plan, preserve_state=True)


def test_unfinished_shipping_refuses_and_allow_flag_overrides(tmp_path, capsys):
    spec, plan = _built(tmp_path)
    (plan / "_shipping_state").mkdir()
    (plan / "_shipping_state" / "s01.json").write_text(json.dumps({
        "manifest_digest": _digest(plan), "declared_steps": ["commit"],
        "steps": {"commit": "pending"}}))
    with pytest.raises(SystemExit):
        bp.build(_changed(spec), plan, preserve_state=True)
    bp.build(_changed(spec), plan, preserve_state=True, allow_state_drift=True)
    assert "WARNING" in capsys.readouterr().out


def test_unreadable_state_fails_closed(tmp_path):
    spec, plan = _built(tmp_path)
    (plan / "_verify_state").mkdir()
    (plan / "_verify_state" / "s01.json").write_text("{not json")
    with pytest.raises(SystemExit):
        bp.build(_changed(spec), plan, preserve_state=True)


def _git_plan(tmp_path, spec):
    """Build `spec` as a plan inside a throwaway git repo. The rail classifier fails closed
    (every session blocked) when the plan folder has no repo, so a bare tmp_path hides edits."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    plan = tmp_path / "plan"
    bp.build(spec, plan)
    return plan


def _auto(plan, spec):
    from rebuild_drift_guard import auto_edit_allowed
    before = (plan / "manifest.json").read_bytes()
    out = auto_edit_allowed(plan, spec)
    assert (plan / "manifest.json").read_bytes() == before  # live manifest untouched
    return out


def test_recommended_split_moving_checkpoint_parks(tmp_path):
    spec, plan = _built(tmp_path)
    moved = copy.deepcopy(spec)
    moved["sessions"][1]["dispatch"]["requires_human_checkpoint"] = True
    moved["sessions"][1]["dispatch"]["checkpoint"] = {"reason": "r", "decision": "d"}
    verdict, why = _auto(plan, moved)
    assert verdict == "park" and any("dispatch/rail" in r for r in why), why


def test_started_session_edit_parks_and_unrelated_edit_allows(tmp_path):
    spec = _spec()
    plan = _git_plan(tmp_path, spec)  # in a repo, so a park below comes from the started check
    title = copy.deepcopy(spec)
    title["sessions"][0]["title"] = "renamed"
    deliverable = copy.deepcopy(spec)
    deliverable["items"][0]["title"] = "IT-1 reworded"  # same id, new deliverable text
    assert _auto(plan, title) == ("allow", []) and _auto(plan, deliverable) == ("allow", [])  # s01 not started
    prompt = copy.deepcopy(spec)
    prompt["sessions"][0]["prompt"] = "build something else"  # the manifest does not hold the prompt
    prior_art = copy.deepcopy(spec)
    prior_art["items"][0]["prior_art"]["source"] = "a different source"  # nor the item's prior art
    assert _auto(plan, prompt) == ("allow", []) and _auto(plan, prior_art) == ("allow", [])
    (plan / "_closeouts").mkdir(exist_ok=True)
    (plan / "_closeouts" / "s01.json").write_text("{}")
    for edit in (title, deliverable, prompt, prior_art):
        verdict, why = _auto(plan, edit)
        assert verdict == "park" and any("s01 is started" in r for r in why), why
    unrelated = copy.deepcopy(spec)
    unrelated["items"][1]["title"] = "IT-2 reworded"  # s02 has not started
    assert _auto(plan, unrelated)[0] == "allow"


def test_item_text_edit_allows_and_a_restricted_path_parks(tmp_path):
    spec = _spec()
    plan = _git_plan(tmp_path, spec)
    edited = copy.deepcopy(spec)
    edited["items"][0]["title"] = "IT-1 reworded"
    assert _auto(plan, edited) == ("allow", [])  # an item is edited, not dropped
    edited["items"][0]["touches"] = ".env"  # control: the same edit onto a secret path parks
    assert _auto(plan, edited)[0] == "park"


def test_removing_a_checkpoint_parks(tmp_path):
    spec = _spec()
    spec["sessions"][0]["dispatch"].update(  # s01 has no other rail, so the checkpoint is its only one
        requires_human_checkpoint=True, checkpoint={"reason": "r", "decision": "d"})
    plan = _git_plan(tmp_path, spec)
    removed = copy.deepcopy(spec)
    removed["sessions"][0]["dispatch"].pop("requires_human_checkpoint")
    removed["sessions"][0]["dispatch"].pop("checkpoint")
    verdict, why = _auto(plan, removed)
    assert verdict == "park" and any("s01 no longer carries its rail" in r for r in why), why
    assert _auto(plan, copy.deepcopy(spec))[0] == "allow"  # control: nothing removed


def _park(tmp_path, edit, new_session=False):
    spec, plan = _built(tmp_path)
    s = copy.deepcopy(spec)
    if new_session:
        extra = copy.deepcopy(s["sessions"][1])
        extra.update(id="s03", items=[])
        extra["dispatch"] = {**extra["dispatch"], "depends_on": ["s02"]}
        s["sessions"].append(extra)
        edit(extra)
    else:
        edit(s["sessions"][1])
    return _auto(plan, s)


@pytest.mark.parametrize("flag", ["irreversible", "require_human_checkpoint", "guards_irreversible"])
@pytest.mark.parametrize("new_session", [False, True])
def test_every_rail4_alias_parks_even_on_a_new_session(tmp_path, flag, new_session):
    verdict, why = _park(tmp_path, lambda s: s["dispatch"].__setitem__(flag, True), new_session)
    assert verdict == "park", why


def test_rail2_settings_touch_parks_and_control_allows(tmp_path):
    spec, plan = _built(tmp_path)
    s = copy.deepcopy(spec)
    s["items"][0]["touches"] = ".claude/settings.json, tests/test_a.py"
    verdict, why = _auto(plan, s)
    assert verdict == "park" and any("rail 2" in r for r in why), why
    assert _auto(plan, copy.deepcopy(spec))[0] == "allow"


def test_standalone_import_resolves_safe_json():
    scripts_dir = str(Path(__file__).resolve().parent)
    code = f"import sys; sys.path.insert(0, {scripts_dir!r}); import rebuild_drift_guard; print(callable(rebuild_drift_guard.auto_edit_allowed))"
    res = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "True"


def test_checkpoint_or_state_change_resolves_roots_once_across_sessions(tmp_path, monkeypatch):
    """Multi-session manifest+spec comparison must resolve git worktree roots once, not per session."""
    import rebuild_drift_guard as rdg

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
    import auto_policy_paths as app

    spec, plan = _built(tmp_path)
    manifest = json.loads((plan / "manifest.json").read_text())
    calls = 0
    orig = app.resolve_main_checkout_root

    def counting_resolve(p):
        nonlocal calls
        calls += 1
        return orig(p)

    monkeypatch.setattr(app, "resolve_main_checkout_root", counting_resolve)
    reasons = rdg.checkpoint_or_state_change(manifest, manifest, set(), plan, spec, spec)
    assert reasons == []
    assert calls == 1
