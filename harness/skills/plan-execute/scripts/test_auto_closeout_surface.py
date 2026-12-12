"""SH-01 & SH-02 tests: closeout normalization, 1-shot schema repair, and empty-surface auto-base."""
# ruff: noqa: F811  (shim and deployed_home are fixtures imported from test_verifier_wiring)

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_policy as ap  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
import empty_surface as es  # noqa: E402
import review_context as rvs  # noqa: E402
import run_state_io as rsi  # noqa: E402
import verifier_park as vpk  # noqa: E402
import verify as vfy  # noqa: E402
from test_verifier_wiring import (  # noqa: E402, F401
    GATE, SID, _fixture_tree, _git, _reviews, _run_the_registry_gate, _state,
    deployed_home, shim,
)


def _block(payload: dict, tail: str = "") -> str:
    return f"Summary.\n\n<plan-execute-closeout>\n{json.dumps(payload)}\n</plan-execute-closeout>{tail}"


def _make_closeout(**extra) -> dict:
    base = {
        "session": "s01",
        "result": "DONE",
        "items_completed": ["wake-02"],
        "items_blocked": [],
        "notes": {"s01": "done"},
    }
    base.update(extra)
    return base


def _committed_plan(tmp_path: Path, *, with_commit: bool = True, record_session_base: bool = True) -> tuple[Path, str]:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    root = plan_dir.parent.parent
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    if with_commit:
        _git(root, "commit", "-qam", "session work committed")
    else:
        _git(root, "checkout", "--", "a.py")
    if record_session_base:
        rsi.log_event(plan_dir, "session_base_recorded", session_ids=[SID], base_ref=base)
    return plan_dir, base


# ---------------------------------------------------------------------------
# SH-01: Closeout normalization & 1-shot schema repair
# ---------------------------------------------------------------------------

def test_uppercase_item_id_normalized_zero_cost(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = _block(_make_closeout(
        result="PARTIAL",
        items_completed=["WAKE-02"],
        items_blocked=["WAKE-03"],
    ))
    got = cp.run_pipeline(raw, "s01", ["wake-02", "wake-03"], plan_dir=plan_dir)
    assert got["status"] == "ok", got
    assert got["parsed"]["items_completed"] == ["wake-02"]
    assert got["parsed"]["items_blocked"] == ["wake-03"]
    assert any("closeout_normalized" in w for w in got.get("warnings", [])), got
    counts = ap.get_auto_action_counts(plan_dir, "s01")
    assert counts == {"session_auto_actions": 0, "plan_auto_actions": 0}


@pytest.mark.parametrize("tail", [
    '", "stop_reason": "end_turn", "is_error": false}',
    '"}}\n',
    '  ---  \n',
])
def test_harmless_trailing_json_envelope_stripped(tail: str) -> None:
    raw = _block(_make_closeout(), tail=tail)
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "ok", got
    assert any("closeout_normalized" in w for w in got.get("warnings", [])), got


def test_substantive_trailing_text_still_rejected() -> None:
    raw = _block(_make_closeout(), tail="\nWait, actually I forgot to run the tests.")
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "json_error", got


def test_trailing_debris_with_closeout_field_not_stripped() -> None:
    raw = _block(_make_closeout(), tail='", "result": "BLOCKED"}')
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "json_error", got


def test_case_fold_normalizes_matching_notes_keys() -> None:
    raw = _block(_make_closeout(
        result="BLOCKED",
        items_completed=[],
        items_blocked=["WAKE-02"],
        notes={"WAKE-02": "needs a credential"},
    ))
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "ok", got
    assert got["parsed"]["items_blocked"] == ["wake-02"]
    assert got["parsed"]["notes"]["wake-02"] == "needs a credential"

    # When canonical key already exists in notes, keep canonical value intact
    raw_both = _block(_make_closeout(
        result="BLOCKED",
        items_completed=[],
        items_blocked=["wake-02"],
        notes={"wake-02": "canonical reason", "WAKE-02": "stale reason"},
    ))
    got_both = cp.run_pipeline(raw_both, "s01", ["wake-02"])
    assert got_both["status"] == "ok", got_both
    assert got_both["parsed"]["notes"]["wake-02"] == "canonical reason"


def test_case_fold_duplicate_within_same_list_rejected() -> None:
    for items in (["wake-02", "WAKE-02"], ["WAKE-02", "wake-02"]):
        raw = _block(_make_closeout(items_completed=items))
        got = cp.run_pipeline(raw, "s01", ["wake-02"])
        assert got["status"] == "semantic_error", got
        assert not got.get("retryable_schema_error")
        assert any("duplicate" in v for v in got["violations"]), got


@pytest.mark.parametrize("vs", [
    {"result": "not_run"},
    {"result": "not_run", "reason": "   "},
    {"result": "not_run", "reason": None},
])
def test_verify_skill_not_run_defaults_reason(vs: dict) -> None:
    raw = _block(_make_closeout(verify_skill=vs))
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "ok", got
    reason = got["parsed"]["verify_skill"]["reason"]
    assert isinstance(reason, str) and reason.strip()
    assert any("closeout_normalized" in w for w in got.get("warnings", [])), got


def test_verify_skill_fail_without_reason_still_rejected() -> None:
    raw = _block(_make_closeout(verify_skill={"result": "fail"}))
    got = cp.run_pipeline(raw, "s01", ["wake-02"])
    assert got["status"] == "semantic_error", got


def test_strict_refusal_on_unknown_double_counted_and_ambiguous_case() -> None:
    # Unknown item ID
    raw_unknown = _block(_make_closeout(items_completed=["UNKNOWN-99"]))
    got_unknown = cp.run_pipeline(raw_unknown, "s01", ["wake-02"])
    assert got_unknown["status"] == "semantic_error"
    assert not got_unknown.get("retryable_schema_error")

    # Double-counted item across completed and blocked (after case-fold)
    raw_double = _block(_make_closeout(items_completed=["WAKE-02"], items_blocked=["wake-02"]))
    got_double = cp.run_pipeline(raw_double, "s01", ["wake-02"])
    assert got_double["status"] == "semantic_error"
    assert not got_double.get("retryable_schema_error")

    # Ambiguous case collision in manifest scope -> refuse normalization
    raw_ambig = _block(_make_closeout(items_completed=["WAKE-02"]))
    got_ambig = cp.run_pipeline(raw_ambig, "s01", ["Wake-02", "wake-02"])
    assert got_ambig["status"] == "semantic_error"
    assert not got_ambig.get("retryable_schema_error")


def test_first_remaining_schema_error_retryable_and_charges_budget(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    bad = _make_closeout()
    del bad["notes"]
    raw = _block(bad)

    first = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert first["status"] == "schema_error"
    assert first.get("retryable_schema_error") is True
    assert ap.get_auto_action_counts(plan_dir, "s01") == {"session_auto_actions": 1, "plan_auto_actions": 1}

    second = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=1)
    assert second["status"] == "schema_error"
    assert second.get("retryable_schema_error") is False
    assert ap.get_auto_action_counts(plan_dir, "s01") == {"session_auto_actions": 1, "plan_auto_actions": 1}

    # auto_mode=False -> not retryable, never charged
    plan_off = tmp_path / "plan_off"
    plan_off.mkdir()
    ap.set_auto_mode(plan_off, False)
    off = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_off, schema_repair_attempts=0)
    assert off["status"] == "schema_error"
    assert not off.get("retryable_schema_error")
    assert ap.get_auto_action_counts(plan_off, "s01") == {"session_auto_actions": 0, "plan_auto_actions": 0}

    # plan_dir=None -> never retryable without auto_mode check / budget
    no_dir = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=None, schema_repair_attempts=0)
    assert no_dir["status"] == "schema_error"
    assert no_dir.get("retryable_schema_error") is False


# ---------------------------------------------------------------------------
# SH-02: Empty review surface auto-base resolution
# ---------------------------------------------------------------------------

def test_empty_surface_auto_resolves_from_session_base_recorded(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir, base = _committed_plan(tmp_path, with_commit=True, record_session_base=True)
    ap.set_auto_mode(plan_dir, True)
    co_path = plan_dir / "_closeouts" / f"{SID}.json"
    digest_before = json.loads(co_path.read_text())["_closeout_digest"]

    out1 = _run_the_registry_gate(plan_dir)
    assert out1["action"] == "indeterminate", out1
    assert out1.get("review_base_auto_resolved") == base
    assert _state(plan_dir).get("transport_indeterminate", {}) == {}
    assert _state(plan_dir)["rework_count"] == 0

    co_after = json.loads(co_path.read_text())
    assert co_after["review_base"] == base
    assert co_after["_closeout_digest"] == digest_before
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines()]
    assert any(e.get("event") == "review_base_auto_resolved" and e.get("review_base") == base for e in events)

    # Resuming the gate now uses the persisted review_base and passes review
    out2 = vfy.verify_run_argv(plan_dir, SID, GATE)
    assert out2["action"] == "passed", out2
    assert len(_reviews(shim)) == 1


def test_empty_surface_auto_mode_false_preserves_halt(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir, _ = _committed_plan(tmp_path, with_commit=True, record_session_base=True)
    ap.set_auto_mode(plan_dir, False)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert _state(plan_dir).get("transport_indeterminate", {}) == {}
    co_after = json.loads((plan_dir / "_closeouts" / f"{SID}.json").read_text())
    assert "review_base" not in co_after


def test_empty_surface_genuinely_empty_diff_still_halts_under_auto(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir, _ = _committed_plan(tmp_path, with_commit=False, record_session_base=True)
    ap.set_auto_mode(plan_dir, True)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert _state(plan_dir).get("transport_indeterminate", {}) == {}


def test_empty_surface_no_infinite_loop_on_second_attempt(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir, base = _committed_plan(tmp_path, with_commit=True, record_session_base=True)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, SID)
    state = _state(plan_dir)

    res1 = vpk.indeterminate(plan_dir, SID, state, GATE, "empty", {"stdout": f"{es.MARKER}\n"})
    assert res1["action"] == "indeterminate", res1
    assert state.get("transport_indeterminate", {}) == {}

    # Even if SURFACE: empty fires again on the same attempt, it must halt instead of looping
    res2 = vpk.indeterminate(plan_dir, SID, state, GATE, "empty", {"stdout": f"{es.MARKER}\n"})
    assert res2["action"] == "halted" and res2.get("empty_surface") is True, res2
    assert state.get("transport_indeterminate", {}) == {}


def test_empty_surface_merge_base_fallback_under_auto(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    root = plan_dir.parent.parent
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    _git(root, "branch", "-f", "main", base)
    _git(root, "checkout", "-q", "-b", "feature-s01")
    _git(root, "commit", "-qam", "branch commit without session_base_recorded")
    ap.set_auto_mode(plan_dir, True)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "indeterminate", out
    assert out.get("review_base_auto_resolved") == base
    assert _state(plan_dir).get("transport_indeterminate", {}) == {}
    assert rvs.recorded_base(str(plan_dir), SID) == base


def test_empty_surface_merged_main_only_stays_halted_under_auto(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    root = plan_dir.parent.parent
    _git(root, "checkout", "--", "a.py")  # session wrote NOTHING
    _git(root, "branch", "-M", "main")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "-q", "origin", "main")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    rvs.record_base(str(plan_dir), SID, base)
    _git(root, "checkout", "-q", "-b", "work")
    _git(root, "checkout", "-q", "main")
    (root / "someone_else.py").write_text("X = 1\n")
    _git(root, "add", "someone_else.py")
    _git(root, "commit", "-qm", "other people's PR")
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "work")
    _git(root, "merge", "-q", "--ff-only", "main")
    ap.set_auto_mode(plan_dir, True)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "review_base_auto_resolved" not in out
    co_after = json.loads((plan_dir / "_closeouts" / f"{SID}.json").read_text())
    assert "review_base" not in co_after


def test_empty_surface_merge_base_equals_head_refuses_under_auto(tmp_path: Path, shim, deployed_home) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    root = plan_dir.parent.parent
    _git(root, "checkout", "--", "a.py")
    _git(root, "branch", "-M", "main")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "-q", "origin", "main")
    ap.set_auto_mode(plan_dir, True)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "review_base_auto_resolved" not in out


def test_empty_surface_out_of_scope_commit_plus_merged_main_stays_halted_under_auto(
    tmp_path: Path, shim, deployed_home,
) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    manifest_path = plan_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    for sess in manifest["sessions"]:
        if sess["id"] == SID:
            sess["review_scope"] = ["src"]
    manifest_path.write_text(json.dumps(manifest, indent=2))

    root = plan_dir.parent.parent
    _git(root, "checkout", "--", "a.py")
    _git(root, "branch", "-M", "main")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "-q", "origin", "main")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    rvs.record_base(str(plan_dir), SID, base)

    _git(root, "checkout", "-q", "-b", "work")
    (root / "NOTES.md").write_text("out-of-scope note\n")
    _git(root, "add", "NOTES.md")
    _git(root, "commit", "-qm", "out-of-scope session commit")

    _git(root, "checkout", "-q", "main")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "someone_else.py").write_text("X = 1\n")
    _git(root, "add", "src/someone_else.py")
    _git(root, "commit", "-qm", "other people's PR in src")
    _git(root, "push", "-q", "origin", "main")

    _git(root, "checkout", "-q", "work")
    _git(root, "merge", "-q", "--no-edit", "main")
    ap.set_auto_mode(plan_dir, True)

    out = _run_the_registry_gate(plan_dir)
    assert out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "review_base_auto_resolved" not in out
    co_after = json.loads((plan_dir / "_closeouts" / f"{SID}.json").read_text())
    assert "review_base" not in co_after


def test_empty_surface_excluded_commit_plus_merged_main_stays_halted_under_auto(
    tmp_path: Path, monkeypatch,
) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    manifest_path = plan_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    for sess in manifest["sessions"]:
        if sess["id"] == SID:
            sess["review_scope"] = ["src"]
    manifest_path.write_text(json.dumps(manifest, indent=2))

    root = plan_dir.parent.parent
    _git(root, "checkout", "--", "a.py")
    _git(root, "branch", "-M", "main")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "-q", "origin", "main")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    rvs.record_base(str(plan_dir), SID, base)

    _git(root, "checkout", "-q", "-b", "work")
    (root / "src" / "generated").mkdir(parents=True, exist_ok=True)
    (root / "src" / "generated" / "out.txt").write_text("generated\n")
    _git(root, "add", "src/generated/out.txt")
    _git(root, "commit", "-qm", "excluded session commit")

    _git(root, "checkout", "-q", "main")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "someone_else.py").write_text("X = 1\n")
    _git(root, "add", "src/someone_else.py")
    _git(root, "commit", "-qm", "other people's PR in src")
    _git(root, "push", "-q", "origin", "main")

    _git(root, "checkout", "-q", "work")
    _git(root, "merge", "-q", "--no-edit", "main")
    ap.set_auto_mode(plan_dir, True)
    monkeypatch.setenv(rvs.EXCLUDE_ENV, "src/generated")
    vfy.verify_begin(plan_dir, SID)
    state = _state(plan_dir)

    out = es.block(plan_dir, SID, state, GATE, "empty", f"{es.MARKER}\n")
    assert out is not None and out["action"] == "halted" and out.get("empty_surface") is True, out
    assert "review_base_auto_resolved" not in out
    co_after = json.loads((plan_dir / "_closeouts" / f"{SID}.json").read_text())
    assert "review_base" not in co_after


def test_schema_repair_respects_no_auto_breaker_and_writes_decision_artifact(tmp_path: Path) -> None:
    import argparse  # noqa: PLC0415
    import closeout_pipeline as cp  # noqa: PLC0415

    d1, d2 = tmp_path / "one", tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    plan_dir = _fixture_tree(d1, restricted=False)
    ap.set_auto_mode(plan_dir, True)
    bad_raw = _block({"session": SID, "result": "DONE"})

    # 1. Explicit --no-auto overrides persisted auto_mode and denies retry
    res_no = cp.run_pipeline(
        bad_raw, SID, ["item-1"], plan_dir=plan_dir, schema_repair_attempts=0,
        args=argparse.Namespace(auto=False, no_auto=True),
    )
    assert res_no["status"] == "schema_error" and res_no.get("retryable_schema_error") is False
    assert not list((plan_dir / "_decisions").glob(f"{SID}.auto-*.md"))

    # 2. Exhausted session action budget halts retry without charging
    for _ in range(8):
        ap.charge_auto_action(plan_dir, SID, "repair")
    res_cap = cp.run_pipeline(bad_raw, SID, ["item-1"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert res_cap["status"] == "schema_error" and res_cap.get("retryable_schema_error") is False
    assert ap.get_auto_action_counts(plan_dir, SID)["session_auto_actions"] == 8

    # 3. Fresh session with budget writes _decisions/<sid>.auto-*.md + run.ndjson event
    plan_dir2 = _fixture_tree(d2, restricted=False)
    ap.set_auto_mode(plan_dir2, True)
    res_ok = cp.run_pipeline(bad_raw, SID, ["item-1"], plan_dir=plan_dir2, schema_repair_attempts=0)
    assert res_ok["status"] == "schema_error" and res_ok.get("retryable_schema_error") is True
    decisions = list((plan_dir2 / "_decisions").glob(f"{SID}.auto-*.md"))
    assert len(decisions) == 1 and "closeout_repair" in decisions[0].read_text()


def test_empty_surface_auto_base_respects_breaker_and_records_decision(tmp_path: Path) -> None:
    d_cap, d_ok = tmp_path / "capped", tmp_path / "ok"
    d_cap.mkdir()
    d_ok.mkdir()
    # 1. Exhausted budget blocks auto-resolve BEFORE mutating _closeouts/<sid>.json
    plan_dir = _fixture_tree(d_cap, restricted=False)
    root = plan_dir.parent.parent
    _git(root, "checkout", "--", "a.py")
    (root / "a.py").write_text("X = 2\n")
    _git(root, "add", "a.py")
    _git(root, "commit", "-qm", "session work")
    ap.set_auto_mode(plan_dir, True)
    for _ in range(8):
        ap.charge_auto_action(plan_dir, SID, "repair")
    vfy.verify_begin(plan_dir, SID)
    out_cap = es.block(plan_dir, SID, _state(plan_dir), GATE, "empty", f"{es.MARKER}\n")
    assert out_cap is not None and out_cap["action"] == "halted" and out_cap.get("empty_surface") is True
    assert "review_base" not in json.loads((plan_dir / "_closeouts" / f"{SID}.json").read_text())

    # 2. Within budget charges action and writes _decisions/<sid>.auto-*.md
    plan_dir2 = _fixture_tree(d_ok, restricted=False)
    root2 = plan_dir2.parent.parent
    _git(root2, "checkout", "--", "a.py")
    base2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root2, check=True, capture_output=True, text=True).stdout.strip()
    rvs.record_base(str(plan_dir2), SID, base2)
    (root2 / "a.py").write_text("X = 2\n")
    _git(root2, "add", "a.py")
    _git(root2, "commit", "-qm", "session work")
    ap.set_auto_mode(plan_dir2, True)
    vfy.verify_begin(plan_dir2, SID)
    out_ok = es.block(plan_dir2, SID, _state(plan_dir2), GATE, "empty", f"{es.MARKER}\n")
    assert out_ok is not None and out_ok.get("review_base_auto_resolved") == base2
    assert ap.get_auto_action_counts(plan_dir2, SID)["session_auto_actions"] == 1
    decisions = list((plan_dir2 / "_decisions").glob(f"{SID}.auto-*.md"))
    assert len(decisions) == 1 and "empty_surface_auto_base" in decisions[0].read_text()
