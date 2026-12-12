"""GAT-01 — the registry class decides what carries over a moved main; a carried gate
is copied, never invoked. Split from ``test_land_carry.py`` (file-size limit), whose
fixtures it imports.

    pytest skills/plan-execute/scripts/test_land_gate_split.py -q
"""

import json

import pytest

import land_carry as lc
import land_state as lst
from _land_fixture import build_repo, isolate
from test_land_carry import TEST, REVIEW, OLD, SLUG, SKILL, Repo, _events, _state

CI_CARRY = {**TEST, "phase2": "carry"}


def _ci_gates(**by_id):
    st = _state()
    st["argv_gates"] = {gid: {"gate_id": gid, "outcome": "pass", "gate_key": OLD,
                              "findings_count": 0, "full_at": lst.now(), **rec}
                        for gid, rec in by_id.items()}
    return st


def _apply_ci(tmp_path, st, gates):
    fx = build_repo(tmp_path)
    iso = isolate(fx, SLUG)
    lc.apply(iso["plan_dir"], lst.context(iso["plan_dir"]), st, gates, "new",
             {"decision": "carry", "reason": None, "classes": {}, "basis": {"main_head": "M2"}})
    return st


def test_apply_carries_only_review_gates_and_never_invokes_them(tmp_path, monkeypatch):
    import land_gate as lg  # noqa: PLC0415
    st = _ci_gates(**{"ci-check": {}, "fast": {}, "unknown": {}, "missing": {}, "review": {}})
    gates = [("ci-check", CI_CARRY), ("fast", {**TEST, "phase2": "fast"}),
             ("unknown", {**TEST, "phase2": "sometimes"}), ("missing", TEST), ("review", REVIEW)]
    _apply_ci(tmp_path, st, gates)
    assert set(st["argv_gates"]) == {"review"}   # a test gate runs again, whatever the registry says
    rec = st["argv_gates"]["review"]
    assert (rec["carried_from"], rec["carried_n"], rec["gate_key"]) == (OLD, 0, "new")
    assert st["carried_gates"] == ["review"] and st["carried_from_main"] == "M1"
    assert st["ran_gates"] == ["ci-check", "fast", "missing", "unknown"] and "ci_only_gates" not in st
    monkeypatch.setattr(lg, "_run_argv_step", lambda *a: pytest.fail("a carried gate was run"))
    assert lg._cached_pass(st, "review", "new") is rec     # what step_gate asks before any run
    assert lg._cached_pass(st, "ci-check", "new") is None  # a test gate has nothing to replay


@pytest.mark.parametrize("mode", ["off", "shadow", "on"])
@pytest.mark.parametrize("phase", ["1", "2"])
def test_a_test_gate_never_carries_whatever_the_phase2_setting_or_window(
        tmp_path, monkeypatch, mode, phase):
    """LND-03: ci-check carried only in an open phase-2 window with PHASE2_MODE on; it does not now."""
    import land_phase2 as lp2  # noqa: PLC0415
    monkeypatch.setattr(lp2, "PHASE2_MODE", mode)
    monkeypatch.setattr(lst, "remaining", lambda: 100 if phase == "2" else None)
    monkeypatch.setattr(lp2, "lst", lst)
    st = _ci_gates(**{"ci-check": {}, "review": {}})
    st["phase"] = phase
    _apply_ci(tmp_path, st, [("ci-check", CI_CARRY), ("review", {**REVIEW, "phase2": "fast"})])
    assert set(st["argv_gates"]) == {"review"} and st["carried_gates"] == ["review"]
    ev = [json.loads(ln) for f in tmp_path.rglob("run.ndjson") for ln in f.read_text().splitlines()]
    assert "shadow_carried" not in [e for e in ev if e.get("event") == "land_carry"][-1]


@pytest.mark.parametrize("rec", [{"outcome": "fail"}, {"outcome": "indeterminate"}])
def test_a_failed_or_unsettled_review_gate_never_carries(tmp_path, rec):
    st = _ci_gates(review=rec)
    _apply_ci(tmp_path, st, [("review", REVIEW)])
    assert "review" not in st["argv_gates"] and (st["carried_gates"], st["ran_gates"]) == ([], ["review"])


# --------------------------------------------------------------------------
# LND-03: after a main move both test gates run again, on all three ways a result could be kept
# --------------------------------------------------------------------------
FULL = {"kind": "argv", "argv": ["bash", "scripts/session-quality-gate.sh", "--land-extras"], "phase2": "fast"}
BOTH = [("ci-check", CI_CARRY), ("full-suite-gate", FULL), ("llm-review", REVIEW), ("code-skill", SKILL)]


def _passes(old_key):
    rec = {"outcome": "pass", "gate_key": old_key, "findings_count": 0, "full_at": lst.now()}
    return {"skill_gates": {"code-skill": {**rec, "gate_id": "code-skill"}},
            "argv_gates": {g: {**rec, "gate_id": g} for g, _ in BOTH if g != "code-skill"},
            "on_box_gates": {}}


def _carry_in_open_window(tmp_path, monkeypatch, rel, route):
    """PHASE2_MODE on and the phase-2 window open: where a test pass used to carry."""
    import land_phase2 as lp2  # noqa: PLC0415
    monkeypatch.setattr(lp2, "PHASE2_MODE", "on")
    monkeypatch.setattr(lst, "remaining", lambda: 100)
    monkeypatch.setattr(lp2, "lst", lst)
    r = Repo(tmp_path)
    st = r.approved()
    r.main_moves(rel, "O = 1\n")
    verdict = r.decide(st)
    assert (verdict["decision"], verdict["route"]) == ("carry", route), verdict
    iso = isolate(build_repo(tmp_path / "iso"), SLUG)
    state = {**st, "phase": "2", "carry_basis": st["carry_basis"], **_passes(lc._basis_key(st["carry_basis"]))}
    assert lp2.is_open(state)                                       # the window really is open
    lc.apply(iso["plan_dir"], lst.context(iso["plan_dir"]), state, BOTH, "new", verdict)
    return _events(iso["plan_dir"])[-1]["carried"]


def _documentation_path(tmp_path, monkeypatch):
    import land_regate as lrg  # noqa: PLC0415
    r = Repo(tmp_path)
    st = r.approved()
    kept = lrg._kept(_passes(lc._basis_key(st["carry_basis"])), BOTH, lc._basis_key(st["carry_basis"]))
    return sorted({g for recs in kept.values() for g in recs})


CASES = {"code-route": lambda t, m: _carry_in_open_window(t, m, "src/other.py", "code"),
         "documentation-reuse": _documentation_path,
         "open-phase2-window": lambda t, m: _carry_in_open_window(t, m, "projects/p/memory/h.md", "harvest")}


@pytest.mark.parametrize("how", list(CASES))
def test_main_move_always_runs_both_test_gates(tmp_path, monkeypatch, how):
    carried = CASES[how](tmp_path, monkeypatch)
    assert carried == ["code-skill", "llm-review"], carried          # the reviews stand ...
    assert not {"ci-check", "full-suite-gate"} & set(carried)       # ... both test gates run again


def test_the_land_brief_lists_what_carried_what_ran_and_what_moved():
    import land_gate_split as lgs  # noqa: PLC0415
    st = {"carried_gates": ["ci-check", "llm-review"], "ran_gates": ["full-suite-gate"],
          "carried_from_main": "M1" * 6, "expected": "M2" * 6, "moved_since_ack": ["a.py"]}
    out = lgs.note(st).splitlines()
    assert out[0].startswith("carried from M1M1M1M1M1M1: ci-check, llm-review")
    assert out[1].startswith("ran on M2M2M2M2M2M2: full-suite-gate")
    assert "a.py" in out[2] and lgs.note({"carried_gates": []}) is None
