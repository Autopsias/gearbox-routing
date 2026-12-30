"""An exhausted local commit check keeps isolated changes and blocks dependent sessions."""

from pathlib import Path
from types import SimpleNamespace

import article_block as ab
import auto_policy as ap
import commit_preflight as cpf
import commit_rework as crw
import manifest_io as mio
import run
import run_state_io as rsi
from test_commit_rework import _build_fixture_plan, _statuses, _write_closeout_file
import worktree as wt


def test_exhausted_isolated_staged_check_blocks_only_its_dependency_branch(tmp_path, monkeypatch):
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    base = {"title": "Check member", "model": "Sonnet", "prompt": "do it"}
    sessions = [
        {**base, "id": "s01", "items": ["it-1"], "dispatch": {"parallel_group": "g", "isolation": "worktree"}},
        {**base, "id": "s02", "items": ["it-2"], "dispatch": {"depends_on": ["s01"]}},
        {**base, "id": "s03", "items": ["it-3"]},
    ]
    root, plan = _build_fixture_plan(tmp_path, sessions)
    member = Path(wt.prepare_members(plan, mio.load_manifest(plan), ["s01"], project_root=root)["s01"])
    edited = member / "src" / "app.py"
    edited.write_text("VALUE = 2\n")
    wt.git(["add", "src/app.py"], member, check=True)
    ap.set_auto_mode(plan, True)
    ab.apply_mutation(plan / "PLAN.html", "s01", status="DOING", note=None)
    monkeypatch.setattr(run, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured = []
    monkeypatch.setattr(run, "_out", lambda obj, **kw: captured.append(obj))
    output = "=== plain append with no lock (1 BLOCKING) ===\nsrc/app.py:1  writer"
    violation = cpf._record_check("check_shared_append", 1, output, "")
    assert violation and violation["repairable"]
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: {"ok": False, **violation})
    co = _write_closeout_file(tmp_path, "co.txt", "s01", ["it-1"])
    run.cmd_apply(plan, "s01", co, args=SimpleNamespace(auto=True, auto_max_rework=0))
    assert captured[-1]["action"] == "blocked"
    assert captured[-1]["recovery"]["next"] == "continue_independent"
    assert not rsi.is_halted(plan)
    assert _statuses(plan)["s01"] == "BLOCKED" and _statuses(plan)["it-1"] != "DONE"
    assert edited.read_text() == "VALUE = 2\n"
    assert wt.git(["diff", "--cached", "--name-only"], member)[1] == ""
    assert ap.get_auto_action_counts(plan, "s01")["session_auto_actions"] == 0
    run.cmd_plan(plan, False, None, auto=True)
    assert [s["id"] for s in captured[-1]["batch"]] == ["s03"]
    assert set(captured[-1]["blocked_by_upstream"]) == {"s02", "g-integration"}


def test_exhausted_staged_check_keeps_shared_dirty_checkout_stopped(tmp_path):
    base = {"title": "Shared checkout", "model": "Sonnet", "prompt": "do it"}
    sessions = [{**base, "id": f"s0{i}", "items": [f"it-{i}"]} for i in (1, 2)]
    root, plan = _build_fixture_plan(tmp_path, sessions)
    edited = root / "src" / "app.py"
    edited.write_text("VALUE = 2\n")
    ap.set_auto_mode(plan, True)
    ab.apply_mutation(plan / "PLAN.html", "s01", status="DOING", note=None)
    result = crw.transition_commit_failure(
        plan, mio.load_manifest(plan), "s01", check_id="check_shared_append", repairable=True,
        excerpt="=== plain append with no lock (1 BLOCKING) ===", worktree_path=root,
        source="verify_preflight", args=SimpleNamespace(auto=True, auto_max_rework=0),
    )
    assert result["action"] == "halted" and rsi.is_halted(plan)
    assert edited.read_text() == "VALUE = 2\n"
