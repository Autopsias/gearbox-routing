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


# ---------------------------------------------------------------------------
# CO-01: --auto verify_skill synonyms, missing & allowlisted semantic_error repair
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("raw_val", "expected"), [
    ("passed", "pass"),
    ("OK", "pass"),
    ("skipped", "not_run"),
])
def test_auto_verify_skill_result_synonyms_gated_on_auto(tmp_path: Path, raw_val: str, expected: str) -> None:
    plan_auto = tmp_path / "auto"
    plan_auto.mkdir()
    ap.set_auto_mode(plan_auto, True)
    raw = _block(_make_closeout(verify_skill={"result": raw_val}))

    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_auto)
    assert got["status"] == "ok", got
    assert got["parsed"]["verify_skill"]["result"] == expected
    assert any("closeout_normalized: verify_skill.result" in w for w in got.get("warnings", [])), got

    # Non---auto (auto_mode=False and plan_dir=None) stays 100% unchanged
    plan_off = tmp_path / "off"
    plan_off.mkdir()
    ap.set_auto_mode(plan_off, False)
    off = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_off)
    assert off["status"] == "semantic_error", off
    assert not off.get("retryable_schema_error")
    assert not any("verify_skill.result" in w for w in off.get("warnings", []))

    no_dir = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=None)
    assert no_dir["status"] == "semantic_error", no_dir
    assert not no_dir.get("retryable_schema_error")


def test_auto_verify_skill_fail_synonyms_never_retry_on_done(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    for bad_val in ("failed", "ERROR", "fail", "FAIL", " fail "):
        raw = _block(_make_closeout(verify_skill={"result": bad_val, "reason": "tests broke"}))
        got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
        assert got["status"] == "semantic_error", got
        assert got.get("retryable_schema_error") is False, got
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


def test_auto_semantic_error_allowlist_and_exclusions(tmp_path: Path) -> None:
    # 1. Allowlisted: uncovered items, case-fold duplicate, invalid verify_skill.result, malformed decision_brief
    cases = [
        _make_closeout(items_completed=[], items_blocked=[]),
        _make_closeout(items_completed=["wake-02", "WAKE-02"]),
        _make_closeout(verify_skill={"result": "bogus"}),
        _make_closeout(result="BLOCKED", items_completed=[], items_blocked=["wake-02"]),
    ]
    for idx, payload in enumerate(cases):
        p = tmp_path / f"allow_{idx}"
        p.mkdir()
        ap.set_auto_mode(p, True)
        got = cp.run_pipeline(
            _block(payload), "s01", ["wake-02"],
            plan_schema_version=9, plan_dir=p, schema_repair_attempts=0,
        )
        assert got["status"] == "semantic_error", got
        assert got.get("retryable_schema_error") is True, (idx, got)
        decs = list((p / "_decisions").glob("s01.auto-*.md"))
        assert len(decs) == 1
        assert got["violations"][0] in decs[0].read_text()

    # 2. Excluded: session mismatch halts immediately and never charges budget (semantic_error and schema_error)
    p_sess = tmp_path / "excl_session"
    p_sess.mkdir()
    ap.set_auto_mode(p_sess, True)
    got_sess = cp.run_pipeline(
        _block(_make_closeout(session="s99")), "s01", ["wake-02"],
        plan_dir=p_sess, schema_repair_attempts=0,
    )
    assert got_sess["status"] == "semantic_error"
    assert got_sess.get("retryable_schema_error") is False
    bad_schema_sess = _make_closeout(session="s99")
    del bad_schema_sess["notes"]
    got_schema_sess = cp.run_pipeline(
        _block(bad_schema_sess), "s01", ["wake-02"],
        plan_dir=p_sess, schema_repair_attempts=0,
    )
    assert got_schema_sess["status"] == "schema_error"
    assert got_schema_sess.get("retryable_schema_error") is False
    assert ap.get_auto_action_counts(p_sess, "s01")["session_auto_actions"] == 0


def test_auto_skipped_verify_skill_preserves_repo_verify_reason_check(tmp_path: Path) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    ap.set_auto_mode(plan_dir, True)
    rsi.log_event(
        plan_dir, "dispatch_started", session_ids=[SID],
        verify_skills={SID: {"path": ".claude/skills/verify/SKILL.md", "base": "0" * 40}},
    )
    raw = _block({
        "session": SID, "result": "DONE", "items_completed": ["item-1"], "items_blocked": [],
        "notes": {SID: "done"}, "verify_skill": {"result": "skipped"},
    })
    got = cp.run_pipeline(raw, SID, ["item-1"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "semantic_error", got
    assert any("must explain why the dispatched project check did not run" in v for v in got["violations"])
    assert got.get("retryable_schema_error") is True


def test_closeout_repair_respects_checkpoint_credentials_and_no_auto(tmp_path: Path) -> None:
    import argparse  # noqa: PLC0415

    # 1. Missing closeout with raw credentials/auth signal -> Rail 3 blocks retry
    p_cred = tmp_path / "cred"
    p_cred.mkdir()
    ap.set_auto_mode(p_cred, True)
    got_cred = cp.run_pipeline(
        "Stopped because missing credentials and 401 unauthorized from API.",
        "s01", ["wake-02"], plan_dir=p_cred, schema_repair_attempts=0,
    )
    assert got_cred["status"] == "missing"
    assert got_cred.get("error")
    assert got_cred.get("retryable_schema_error") is False
    assert got_cred.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_AUTH_CREDENTIALS

    # 1b. Raw credentials/auth warning BEFORE a parsed closeout with uncovered items -> Rail 3 still blocks
    raw_prose_cred = (
        "Stopped because missing credentials and 401 unauthorized from API.\n\n"
        f"<plan-execute-closeout>\n{json.dumps(_make_closeout(items_completed=[]))}\n</plan-execute-closeout>"
    )
    got_prose_cred = cp.run_pipeline(
        raw_prose_cred, "s01", ["wake-02"], plan_dir=p_cred, schema_repair_attempts=0,
    )
    assert got_prose_cred["status"] == "semantic_error"
    assert got_prose_cred.get("retryable_schema_error") is False
    assert got_prose_cred.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_AUTH_CREDENTIALS

    # 2. Parsed closeout with human_checkpoint_reason -> Rail 4 blocks retry
    p_hc = tmp_path / "hc"
    p_hc.mkdir()
    ap.set_auto_mode(p_hc, True)
    got_hc = cp.run_pipeline(
        _block(_make_closeout(items_completed=[], human_checkpoint_reason="Need owner approval")),
        "s01", ["wake-02"], plan_dir=p_hc, schema_repair_attempts=0,
    )
    assert got_hc["status"] == "semantic_error"
    assert got_hc.get("retryable_schema_error") is False
    assert got_hc.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT

    # 3. Manifest requires_human_checkpoint -> Rail 4 blocks retry on missing closeout
    man_dir = tmp_path / "man"
    man_dir.mkdir()
    p_man = _fixture_tree(man_dir, restricted=False)
    mpath = p_man / "manifest.json"
    manifest = json.loads(mpath.read_text())
    manifest["sessions"][0]["requires_human_checkpoint"] = True
    mpath.write_text(json.dumps(manifest, indent=2))
    ap.set_auto_mode(p_man, True)
    got_man = cp.run_pipeline(
        "All done, forgot the closeout tag.", SID, ["item-1"],
        plan_dir=p_man, schema_repair_attempts=0,
    )
    assert got_man["status"] == "missing"
    assert got_man.get("retryable_schema_error") is False
    assert got_man.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT

    # 4. Explicit --no-auto leaves missing and semantic_error outputs untouched (no new diagnostic fields)
    p_no = tmp_path / "no_auto"
    p_no.mkdir()
    ap.set_auto_mode(p_no, True)
    no_auto_args = argparse.Namespace(auto=False, no_auto=True)
    got_no = cp.run_pipeline(
        "All done, forgot the closeout tag.", "s01", ["wake-02"],
        plan_dir=p_no, schema_repair_attempts=0, args=no_auto_args,
    )
    assert got_no == {"status": "missing"}
    got_no_sess = cp.run_pipeline(
        _block(_make_closeout(session="s99")), "s01", ["wake-02"],
        plan_dir=p_no, schema_repair_attempts=0, args=no_auto_args,
    )
    assert got_no_sess["status"] == "semantic_error"
    assert "retryable_schema_error" not in got_no_sess


def test_apply_retryable_closeout_reprompts_once_then_halts(tmp_path: Path) -> None:
    plan_dir = _fixture_tree(tmp_path, restricted=False)
    ap.set_auto_mode(plan_dir, True)
    (plan_dir / "_closeouts" / f"{SID}.json").unlink()
    rsi.log_event(plan_dir, "dispatched", session_ids=[SID])
    rsi.log_event(plan_dir, "receipt_recorded", session_ids=[SID], agent_id="a1", route="task")
    out_file = tmp_path / "missing_closeout.txt"
    out_file.write_text("I completed the changes and tests pass.\n")

    run_py = SCRIPTS / "run.py"
    first = subprocess.run(
        [sys.executable, str(run_py), "apply", str(plan_dir), "--session", SID, "--output-file", str(out_file)],
        capture_output=True, text=True, check=False,
    )
    assert first.returncode == 1, first.stderr
    first_json = json.loads(first.stdout)
    assert first_json["applied"] is False
    assert first_json["failure"] == "missing"
    assert first_json.get("retryable_schema_error") is True
    assert not (plan_dir / "HALT_NOTICE.txt").exists()

    second = subprocess.run(
        [sys.executable, str(run_py), "apply", str(plan_dir), "--session", SID, "--output-file", str(out_file)],
        capture_output=True, text=True, check=False,
    )
    assert second.returncode == 1, second.stderr
    second_json = json.loads(second.stdout)
    assert second_json["applied"] is False
    assert second_json["failure"] == "missing"
    assert not second_json.get("retryable_schema_error")
    assert (plan_dir / "HALT_NOTICE.txt").exists()


@pytest.mark.parametrize("payload", [
    _make_closeout(session="s99"),
    _make_closeout(verify_skill={"result": "fail", "reason": "pytest failed"}),
])
@pytest.mark.parametrize("wrapper", [
    lambda j: f"Summary.\n\n<plan-execute-closeout>\n{j}\n",
    lambda j: f"Summary.\n\n<plan-execute-closeout>\n{j}.",
    lambda j: f"Prose mentioning {{}} and {{unclosed.\n{j}\n</plan-execute-closeout>",
    lambda j: f"Summary without tags.\n{j}\nTrailing prose.",
    lambda j: f"```json\n<plan-execute-closeout>\n{j}\n</plan-execute-closeout>\n```",
    lambda j: f"Prose {{}}.\n{j}&lt;/plan-execute-closeout&gt;",
    lambda j: f"Envelope: {{\"result\": {j}}}",
])
def test_incomplete_closeout_tags_respect_retry_exclusions(tmp_path: Path, payload: dict, wrapper) -> None:
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    raw = wrapper(json.dumps(payload))
    got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
    assert got["status"] == "missing", got
    assert got.get("retryable_schema_error") is False, got
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


def test_incomplete_closeout_tags_respect_safety_rails(tmp_path: Path) -> None:
    for idx, raw in enumerate([
        f"<plan-execute-closeout>\n{json.dumps(_make_closeout(human_checkpoint_reason='Need approval'))}.",
        f"Prose {{}}.\n{json.dumps(_make_closeout(irreversible=True))}\n</plan-execute-closeout>",
    ]):
        plan_dir = tmp_path / f"rail_{idx}"
        plan_dir.mkdir()
        ap.set_auto_mode(plan_dir, True)
        got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
        assert got["status"] == "missing", got
        assert got.get("retryable_schema_error") is False, got
        assert got.get("auto_rail_blocked", {}).get("allowed_auto") is False, got
