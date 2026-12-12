"""`land_covered_by` — a plan gate an at_land gate covers does not run twice at land.

Real git, real `run.py land`, on the shared `_land_fixture`. The plan-declared
`marker-gate` FAILS here, so a land that still ran it could never reach review.

    pytest skills/plan-execute/scripts/test_land_covered.py -q
"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_state as lst  # noqa: E402
from _land_fixture import build_repo, isolate, main_side, record_only, run_cli, work  # noqa: E402

REG = ".claude/eval-gates.json"
CI = {"kind": "argv", "argv": ["/bin/sh", "-c", "true"], "cwd": ".", "timeout": 60,
      "at_land": True}


@pytest.fixture
def fx(tmp_path):
    return build_repo(tmp_path)


def _land(fx, covered_by, candidate, outer_cover=CI):
    """The outer (trusted) registry marks the plan's failing marker-gate as covered by
    ``covered_by`` and holds ``outer_cover`` under that id; the candidate tree's
    registry is ``candidate``."""
    (Path(fx["root"]) / REG).write_text(json.dumps(
        {"marker-gate": {"kind": "argv", "argv": ["/bin/sh", "-c", "exit 1"], "cwd": ".",
                         "timeout": 60, "land_covered_by": covered_by},
         covered_by: outer_cover}))
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    work(iso["tree"], REG, json.dumps(candidate))
    rc, out = run_cli("land", iso["plan_dir"])
    st = lst.load(iso["plan_dir"])
    st["_plan_dir"] = iso["plan_dir"]
    return out, {g["gate_id"]: g for g in st.get("gates") or []}, st


def test_a_gate_covered_by_an_at_land_gate_does_not_run(fx):
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": CI})
    assert out["action"] == "land-awaits-review", out
    assert "marker-gate" not in gates and gates["ci-gate"]["outcome"] == "pass"
    assert st["covered"] == {"marker-gate": "ci-gate"}
    import gate_durations as gd                  # the land logs each gate's run time
    assert len(gd.runs(Path(st["_plan_dir"]).parent.parent)["ci-gate"]) == 1


def test_a_cover_that_is_not_an_at_land_gate_is_ignored(fx):
    # ci-gate exists but is not at_land: it covers nothing, so marker-gate runs and fails.
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": {**CI, "at_land": False}})
    assert out["action"] != "land-awaits-review", out
    assert gates["marker-gate"]["outcome"] == "fail" and st["covered"] == {}


def test_a_plan_cannot_rewrite_the_cover_to_skip_a_gate(fx):
    # The plan's own tree swaps ci-gate's command for a different one. The trusted
    # registry still holds the real command, so the cover does not count.
    hijack = {**CI, "argv": ["/bin/sh", "-c", "echo skipped"]}
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": hijack})
    assert out["action"] != "land-awaits-review", out
    assert gates["marker-gate"]["outcome"] == "fail" and st["covered"] == {}


def test_a_plan_cannot_change_another_field_of_the_cover(fx):
    # Same argv, but the plan's tree changes another field of the covering gate.
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": {**CI, "indeterminate_exit": 3}})
    assert out["action"] != "land-awaits-review", out
    assert gates["marker-gate"]["outcome"] == "fail" and st["covered"] == {}


HOLDER = ("govrun: queue timeout, not a test failure - waited 1500s for a free 'ci' slot and gave up. "
          "Slot 'shared' held by pid 4242 (ci, since 2026-12-01T10:00:00+00:00): make.")


def _ci(rc, **extra):
    """An at_land gate that leaves with `rc` after govrun's queue-timeout line, as ci-check does."""
    return {**CI, "argv": ["/bin/sh", "-c", f"echo \"{HOLDER}\" >&2; exit {rc}"], **extra}


@pytest.mark.parametrize("rc,outcome,park", [(75, "skipped", "gate-indeterminate"),
                                              (1, "fail", "gate-inherited"), (0, "pass", None)])
def test_ci_check_outcome_by_exit_code(fx, rc, outcome, park):
    ci = _ci(rc, indeterminate_exit=75)
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": ci}, outer_cover=ci)
    assert gates["ci-gate"]["outcome"] == outcome, gates
    if park is None:
        assert out["action"] == "land-awaits-review", out
        return
    assert out["action"] != "land-awaits-review", out
    brief = json.dumps(out)
    assert out["kind"] == park, out     # exit 1 fails the same on the base, so the land calls it inherited
    if rc == 75:     # the brief names the slot holder; a real failure does not claim a queue timeout
        assert "held by pid 4242" in brief and "not a test failure" in brief
    else:
        assert "Slot holder" not in brief


def test_ci_check_distinguishes_remote_fallback_queue_timeout_and_marker_error(tmp_path):
    registry = json.loads((Path(__file__).resolve().parents[3] / REG).read_text())["ci-check"]
    assert registry["indeterminate_exit"] == 75
    # The flat 75 is the LEGACY local govrun wrapper only. A remote-fallback or overflow lane
    # would need its own cause-and-lane mapping first: this fails when one reaches ci-check.
    assert not {"cirun", "remote"} & set(" ".join(registry["argv"]).replace("-", " ").split())
    # Exit 73 (marker write failed) is a real error, never "could not decide".
    marker = _ci(73, indeterminate_exit=75)
    _, gates, _ = _land(build_repo(tmp_path / "a"), "ci-gate", {"ci-gate": marker}, outer_cover=marker)
    assert gates["ci-gate"]["outcome"] == "fail"
    # A lane that does not declare 75 (remote fallback, overflow) fails on 75 instead of parking as undecided.
    lane = _ci(75)
    _, gates, _ = _land(build_repo(tmp_path / "b"), "ci-gate", {"ci-gate": lane}, outer_cover=lane)
    assert gates["ci-gate"]["outcome"] == "fail"


def test_registry_transition_resets_once_then_reuses_unchanged_passes(tmp_path):
    import land_gate
    old, new = {"ci-gate": CI}, {"ci-gate": {**CI, "indeterminate_exit": 75}}
    digest = lambda reg: land_gate._gate_set_digest(sorted(reg.items()))   # noqa: E731
    assert digest(old) != digest(new)          # the one reset, at the registry revision
    assert digest(new) == digest(json.loads(json.dumps(new)))   # unchanged afterwards: the pass is reused
    # While the trusted and candidate entries differ, the covered gate runs: no gate loses coverage.
    _, gates, st = _land(build_repo(tmp_path / "a"), "ci-gate", new)       # outer still holds the old entry
    assert st["covered"] == {} and gates["marker-gate"]["outcome"] == "fail"
    _, gates, st = _land(build_repo(tmp_path / "b"), "ci-gate", new, outer_cover=new["ci-gate"])   # once both agree, it is covered
    assert st["covered"] == {"marker-gate": "ci-gate"} and "marker-gate" not in gates


def test_land_record_refuses_a_covered_argv_gate_and_an_unknown_one(fx):
    """LND-04: coverage drops marker-gate from the gate list, but it is still an argv gate and a record would
    be ignored. The kind is read before coverage filtering; a gate the land does not know is refused too."""
    out, gates, st = _land(fx, "ci-gate", {"ci-gate": CI})
    assert out["action"] == "land-awaits-review" and "marker-gate" not in gates, out
    plan_dir = st["_plan_dir"]
    for gate, word in (("marker-gate", "argv gate"), ("no-such-gate", "not a gate")):
        rc, rec = record_only(plan_dir, gate, "passed")
        assert rec["action"] == "error" and word in rec["message"], rec
    assert "marker-gate" not in (lst.load(plan_dir).get("skill_gates") or {})


def test_a_cover_updated_on_origin_still_covers_when_outer_checkout_is_stale(fx):
    # Outer checkout holds the older cover definition, while origin/main moved
    # forward (e.g. adding --stop-after-round 2 to llm-review-high). The plan
    # never touched the registry, so candidate == origin/main and the cover holds.
    (Path(fx["root"]) / REG).write_text(json.dumps(
        {"marker-gate": {"kind": "argv", "argv": ["/bin/sh", "-c", "exit 1"], "cwd": ".",
                         "timeout": 60, "land_covered_by": "ci-gate"},
         "ci-gate": CI}))
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    newer_ci = {**CI, "argv": ["/bin/sh", "-c", "true --from-origin"]}
    main_side(fx, REG, json.dumps({"ci-gate": newer_ci}), msg="origin updates ci-gate")

    rc, out = run_cli("land", iso["plan_dir"])
    st = lst.load(iso["plan_dir"])
    gates = {g["gate_id"]: g for g in st.get("gates") or []}
    assert out["action"] == "land-awaits-review", out
    assert "marker-gate" not in gates and gates["ci-gate"]["outcome"] == "pass"
    assert st["covered"] == {"marker-gate": "ci-gate"}
