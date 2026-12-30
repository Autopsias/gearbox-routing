"""(f) A session that SHIPPED THROUGH MERGED PRs (example-site-belt-lock s02,
2026-10-14), driven through the registry gate the way `verify.py` does. Its work
is already committed, so the surface is empty: that blocks AT ONCE naming
`review_base` -- never three "transport" retries -- and with `review_base` in the
closeout the same tree gets a real review. Split out of test_verifier_wiring.py
for its size bound; the fixtures are that file's.
"""
# ruff: noqa: F811  (shim and deployed_home are fixtures imported from test_verifier_wiring)
import json
import subprocess
import types
from pathlib import Path

import pytest

import empty_surface as es
import mark_done as mkd
import plan_mutate as pm
import review_context as rvs
import run_state_io as rsi
import verify as vfy
from test_plan_mutate import _sessions, make_plan
from test_verifier_wiring import (  # noqa: F401 — shim/deployed_home are fixtures
    SID, _fixture_tree, _git, _reviews, _run_the_registry_gate, _state, deployed_home, shim)
from test_verify import _begin_doing, write_closeout


def _pr_shipped(tmp_path):
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    root = plan_dir.parent.parent
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()
    _git(root, "commit", "-qam", "the session's merged PR")
    return plan_dir, base


def test_an_empty_surface_blocks_once_and_names_review_base(tmp_path, shim, deployed_home):
    plan_dir, _ = _pr_shipped(tmp_path)
    out = _run_the_registry_gate(plan_dir)

    assert _reviews(shim) == [], "nothing to review: no reviewer may be spawned"
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "transport" not in out, out
    assert "review_base" in out["reason"] and "could not RUN" not in out["reason"]
    assert _state(plan_dir)["rework_count"] == 0
    assert _state(plan_dir)["outcome"] == "halted"
    assert _state(plan_dir).get("empty_surface") is True
    assert _state(plan_dir).get("transport_indeterminate", {}) == {}, "not on the transport budget"


def test_review_base_in_the_closeout_gives_a_pr_shipped_session_a_real_review(
        tmp_path, shim, deployed_home):
    plan_dir, base = _pr_shipped(tmp_path)
    rvs.record_base(str(plan_dir), SID, base)   # what the runner caches at dispatch
    co = plan_dir / "_closeouts" / f"{SID}.json"
    rec = json.loads(co.read_text())
    digest = rec["_closeout_digest"]
    rec["review_base"] = base
    co.write_text(json.dumps(rec))
    out = _run_the_registry_gate(plan_dir)

    assert len(_reviews(shim)) == 1, _reviews(shim)
    assert out["action"] == "passed", out
    assert json.loads(co.read_text())["_closeout_digest"] == digest
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines()]
    assert any(e.get("event") == "review_base_declared" and e.get("resolved") == base
               for e in events), "the accepted base is logged for the operator"


def _replayed_plan(tmp_path):
    """Plan with s01 DOING, closeout replayed, and one pending review gate."""
    plan_dir = Path(make_plan(tmp_path, _sessions()))
    _begin_doing(plan_dir, "s01")
    write_closeout(plan_dir, "s01")
    co_path = plan_dir / "_closeouts" / "s01.json"
    co = json.loads(co_path.read_text())
    co["replayed"] = True
    co_path.write_text(json.dumps(co))
    state = {
        "session_id": "s01",
        "manifest_digest": vfy.mio.manifest_digest(plan_dir),
        "gates": ["gate:rev"],
        "on_fail": "rework",
        "max_rework": 1,
        "rework_count": 0,
        "gate_status": {"gate:rev": "pending"},
        "outcome": None,
        "failures": {},
    }
    vfy._save_state(plan_dir, "s01", state)
    return plan_dir, state


def test_empty_surface_halt_settles_verify_state_and_allows_mutations(tmp_path):
    """LND-05 repro: an empty-surface halt must settle verify state so
    add-session, amend-session, and retire-session are never blocked."""
    plan_dir, state = _replayed_plan(tmp_path)
    out = es.block(plan_dir, "s01", state, "gate:rev", "empty surface", "SURFACE: empty\n")
    assert out["action"] == "halted" and out["empty_surface"] is True

    saved = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert saved["outcome"] == "halted" and saved["empty_surface"] is True
    assert pm.in_flight_state(plan_dir)["verify"] == []

    rsi.clear_halt(plan_dir)
    added = pm.add_session(
        plan_dir, sid="s04", title="Follow-up",
        new_items=["w-04|work|Follow-up"], task_class="standard_build",
    )
    assert added["session"] == "s04"
    pm.amend_session(plan_dir, "s04", model="Opus")
    assert pm.retire_session(plan_dir, "s04", reason="done")["retired"] == ["s04"]


@pytest.mark.parametrize("shape", ["flagged", "legacy_event"])
def test_mark_done_force_settles_empty_surface_unsettled_state_with_changelog(
        tmp_path, capsys, shape):
    """LND-05: mark-done --force settles an unsettled empty-surface state and
    records the reason in _changelog.ndjson so plan mutations unblock."""
    plan_dir, state = _replayed_plan(tmp_path)
    state["outcome"] = "blocked"
    if shape == "flagged":
        state["empty_surface"] = True
    else:
        rsi.log_event(plan_dir, "verify_empty_surface", session_ids=["s01"],
                      gate="gate:rev", rework_count=0, excerpt="empty")
    vfy._save_state(plan_dir, "s01", state)

    assert pm.in_flight_state(plan_dir)["verify"] == ["s01"]
    with pytest.raises(pm.MutationError, match="mid-flight"):
        pm.add_session(plan_dir, sid="s04", title="Blocked",
                       new_items=["w-04|work|Blocked"], task_class="standard_build")

    reason = "empty review surface; no code changed"
    args = types.SimpleNamespace(
        session="s01", commit="abc1234", note=None, status="DONE",
        force=True, reason=reason,
    )
    mkd.run_cmd(plan_dir, args)
    out = json.loads(capsys.readouterr().out)
    assert out["marked"] is True and out["settled_empty_surface"] is True

    saved = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert saved["outcome"] == "halted"
    assert saved["settled_by"] == "mark-done --force"
    assert saved["settled_reason"] == reason
    log = pm.read_changelog(plan_dir)
    assert any(e["op"] == "settle-empty-surface" and reason in e["summary"] for e in log)
    assert pm.in_flight_state(plan_dir)["verify"] == []
    assert pm.add_session(
        plan_dir, sid="s04", title="Unblocked",
        new_items=["w-04|work|Unblocked"], task_class="standard_build",
    )["session"] == "s04"


@pytest.mark.parametrize("case", [
    "rework_finding",
    "blocked_with_failure",
    "open_ledger_finding",
    "transport_exhausted",
])
def test_mark_done_force_never_settles_halt_with_real_finding(tmp_path, capsys, case):
    """LND-05 negative: mark-done --force must NEVER settle a verify state that
    carries a real finding (or non-empty-surface block)."""
    plan_dir, state = _replayed_plan(tmp_path)
    if case == "rework_finding":
        state["outcome"] = "rework"
        state["gate_status"]["gate:rev"] = "failed"
        state["failures"]["gate:rev"] = "HIGH: unguarded read in work.py:1"
    elif case == "blocked_with_failure":
        state["outcome"] = "blocked"
        state["empty_surface"] = True
        state["gate_status"]["gate:rev"] = "failed"
        state["failures"]["gate:rev"] = "HIGH: real finding"
    elif case == "open_ledger_finding":
        state["outcome"] = "blocked"
        state["empty_surface"] = True
        ledger = plan_dir / "_verify_state" / "s01.medium.codex.findings.ndjson"
        ledger.write_text(json.dumps({
            "kind": "finding", "fid": "f1", "attempt": 1, "status": "open",
            "severity": "high", "file": "work.py", "summary": "unguarded read",
        }) + "\n")
    else:
        state["outcome"] = "blocked"
        state["transport_indeterminate"] = {"gate:rev": 3}
    expected_outcome = state["outcome"]
    vfy._save_state(plan_dir, "s01", state)

    args = types.SimpleNamespace(
        session="s01", commit="abc1234", note=None, status="DONE",
        force=True, reason="operator attempted force",
    )
    mkd.run_cmd(plan_dir, args)
    out = json.loads(capsys.readouterr().out)
    assert out["marked"] is True
    assert "settled_empty_surface" not in out

    saved = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert saved["outcome"] == expected_outcome and saved["outcome"] not in pm.SETTLED_VERIFY
    assert pm.in_flight_state(plan_dir)["verify"] == []  # s01 is terminal (DONE); verify state itself stayed unsettled
    assert not any(e["op"] == "settle-empty-surface" for e in pm.read_changelog(plan_dir))


def test_zero_edit_session_recommends_mark_done_not_review_base(tmp_path, shim, deployed_home):
    plan_dir, _ = _pr_shipped(tmp_path)
    root = plan_dir.parent.parent
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()
    rvs.record_base(str(plan_dir), SID, head)
    out = _run_the_registry_gate(plan_dir)

    assert _reviews(shim) == [], "nothing to review: no reviewer may be spawned"
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "will NOT widen" in out["reason"], out
    assert f"mark-done --session {SID} --commit {head[:8]} --force" in out["reason"], out
