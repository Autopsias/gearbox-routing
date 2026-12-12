"""R6 §17.1 — the whole land with three gates (review, on-box review, test), each
run counted, across a main move. Split out of test_land_carry.py for file size.

    pytest skills/plan-execute/scripts/test_land_carry_land3.py -q
"""

import shlex
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_carry as lc  # noqa: E402
import land_state as lst  # noqa: E402
from _land_fixture import (_arm_prepush, ack_only, build_repo, isolate, main_side,  # noqa: E402
                           origin_main, verify_only, work)
from land_test_support import _inproc_session, inproc_cli as run_cli  # noqa: E402,F401  (fixture)
from test_land_carry import SLUG, _commit, _events, _g, _settings  # noqa: E402


# --------------------------------------------------------------------------
# The whole land with THREE gates, each run counted: a review gate, a review gate
# only the owner can answer (on-box), and a test gate. Every case runs: land, the
# owner's answers, a main move, land again.
# --------------------------------------------------------------------------
_STUB = """import sys
from pathlib import Path
with Path(sys.argv[1]).open("a") as fh:      # one byte per real run
    fh.write("x")
if sys.argv[2] == "refuse":                  # the policy refusal `verifier_park` reads
    print("VERIFIER: on_box_human")
    print("DEGRADED_FROM: codex_harness_no_claude_verifier")
    sys.exit(2)
"""
N_MD = "1\n2\n3\n4\n5\n6\n"
ONCE = {"review": 1, "review-box": 1, "tests": 1}
KEPT = {"review": 1, "review-box": 1, "tests": 2}      # only the test gate ran again
ALL = {"review": 2, "review-box": 2, "tests": 2}


class Land3:
    """An ACKED land of a plan that changes `src/f.py` and line 1 of the live-state
    file `projects/p/memory/n.md`. The review stub is a file named
    `llm_review_gate.py`, which is what `verify_pass.is_review_gate` keys on."""

    def __init__(self, tmp_path):
        self.counts = tmp_path / "counts"
        self.counts.mkdir()
        stub = tmp_path / "gates" / "llm_review_gate.py"
        stub.parent.mkdir()
        stub.write_text(_STUB)

        def review(gid, mode, **kw):
            return {"kind": "argv", "cwd": ".", "timeout": 60, **kw,
                    "argv": [sys.executable, str(stub), str(self.counts / gid), mode]}
        gates = {"review": review("review", "pass"),
                 "review-box": review("review-box", "refuse", indeterminate_exit=2),
                 "tests": {"kind": "argv", "cwd": ".", "timeout": 60, "argv": [
                     "/bin/sh", "-c", f"printf x >> {shlex.quote(str(self.counts / 'tests'))}; "
                                      "test ! -f projects/p/memory/STOP"]}}
        self.fx = fx = build_repo(tmp_path, gates=gates, plan_gates=sorted(gates))
        (fx["root"] / "settings.json").write_text(_settings())
        _commit(fx["root"], "projects/p/memory/n.md", N_MD, "seed")
        _g(fx["root"], "push", "-q", "origin", "main")
        self.iso = iso = isolate(fx, SLUG)
        self.plan_dir = iso["plan_dir"]
        work(iso["tree"], "src/f.py", "F = 1\n")
        work(iso["tree"], "projects/p/memory/n.md", "plan\n" + N_MD[2:])
        out = self.cli("land", want="land-parked")
        assert (out["kind"], out["on_box"]) == ("gate-on-box-verification", ["review-box"]), out
        assert verify_only(self.plan_dir, "verified-on-box", "read it")[1]["action"] == (
            "land-verified")
        self.cli("land", want="land-awaits-review")
        assert ack_only(self.plan_dir, "ok")[1]["action"] == "land-acked"
        assert self.runs() == ONCE
        st = self.state()                # the key format `_basis_key` rebuilds
        assert st["gate_key"] == lc._basis_key(st["carry_basis"])
        self.key = st["gate_key"]

    def cli(self, cmd, *args, want):
        rc, out = run_cli(cmd, self.plan_dir, *args)
        assert out.get("action") == want, out
        return out

    def runs(self):
        return {g: len((self.counts / g).read_text()) if (self.counts / g).exists() else 0
                for g in ONCE}

    def state(self):
        return lst.load(self.plan_dir)

    def last(self):
        return _events(self.plan_dir)[-1]


CARRIES = [("a live-state path", "projects/p/memory/note.md", "harvested\n"),
           ("a machine-churn settings key only", "settings.json", _settings(model="sonnet"))]


@pytest.mark.parametrize("rel,text", [c[1:] for c in CARRIES], ids=[c[0] for c in CARRIES])
def test_land3_a_runtime_only_move_keeps_the_review_and_the_owner_answer(tmp_path, rel, text):
    """Main moved before `land` ran again, so `step_worktree` popped `gate_key`:
    the review pass and the on-box answer still carry, and only the test re-runs."""
    ld = Land3(tmp_path)
    moved = main_side(ld.fx, rel, text, "harvest")
    out = ld.cli("land", want="landed")
    assert origin_main(ld.fx) not in (moved, None) and out["merge_sha"]
    assert ld.runs() == KEPT
    ev = ld.last()
    assert (ev["decision"], ev["reason"], ev["from_key"]) == ("carry", None, ld.key), ev
    assert (ev["carried"], ev["rerun"]) == (["review", "review-box"], ["tests"]), ev
    assert ev["to_main"] == moved and ev["to_key"] != ld.key


RESETS = [("a hooks/ file", "hooks/guard.py", "x = 1\n", "harness-class"),
          ("a file the plan changes", "projects/p/memory/n.md", N_MD[:-2] + "harvest\n",
           "plan-path-touched")]


@pytest.mark.parametrize("rel,text,reason", [c[1:] for c in RESETS], ids=[c[0] for c in RESETS])
def test_land3_any_other_move_resets_and_every_gate_runs_again(tmp_path, rel, text, reason):
    ld = Land3(tmp_path)
    moved = main_side(ld.fx, rel, text)
    out = ld.cli("land", want="land-parked")             # the owner is asked again
    assert (out["kind"], out["on_box"]) == ("gate-on-box-verification", ["review-box"]), out
    assert origin_main(ld.fx) == moved                   # nothing pushed
    assert ld.runs() == ALL
    st = ld.state()
    assert st["ack"] is None and st["on_box_gates"] == {}
    ev = ld.last()
    assert (ev["decision"], ev["reason"], ev["carried"]) == ("reset", reason, []), ev
    assert ev["rerun"] == ["review", "review-box", "tests"] and ev["from_key"] == ld.key


def test_land3_a_rerun_test_that_fails_drops_the_carried_approval(tmp_path):
    ld = Land3(tmp_path)
    moved = main_side(ld.fx, "projects/p/memory/STOP", "stop\n", "harvest")
    out = ld.cli("land", want="land-parked")
    assert (out["kind"], out["failed"]) == ("gate-failed", ["tests"]), out
    assert origin_main(ld.fx) == moved                   # nothing pushed
    assert ld.runs() == KEPT                             # the carry itself was right
    st = ld.state()
    assert st["ack"] is None and st["invalidated_from"]["carries"]
    carry, reset = _events(ld.plan_dir)[-2:]
    assert (carry["decision"], carry["carried"]) == ("carry", ["review", "review-box"]), carry
    assert (reset["decision"], reset["reason"], reset["gates"]) == (
        "reset", "gate-result", ["tests"]), reset


def test_land3_an_answer_from_an_older_candidate_is_asked_again(tmp_path):
    """The stale-key protection on the rebuilt-worktree path, where the old key is
    rebuilt from the basis: a record stamped for an older candidate is dropped by
    the carry, never re-keyed, so the owner is asked again and nothing pushes."""
    ld = Land3(tmp_path)
    st = ld.state()
    st["on_box_gates"]["review-box"]["gate_key"] = "M0:P0:X0:G"
    lst.save(ld.plan_dir, lst.context(ld.plan_dir), st)
    moved = main_side(ld.fx, "projects/p/memory/note.md", "harvested\n", "harvest")
    out = ld.cli("land", want="land-parked")
    assert (out["kind"], out["on_box"]) == ("gate-on-box-verification", ["review-box"]), out
    assert origin_main(ld.fx) == moved
    assert ld.runs() == {"review": 1, "review-box": 2, "tests": 2}
    carry = _events(ld.plan_dir)[-2]
    assert (carry["decision"], carry["carried"], carry["rerun"]) == (
        "carry", ["review"], ["review-box", "tests"]), carry
    assert ld.state()["ack"] is None                     # the carried ack went with it


def test_land3_a_harvest_inside_the_push_window_carries(tmp_path):
    """The `land_push._resync` path: `gate_key` is still in the state, and the
    carry is the same one. The race commit is a live-state file (a harvest)."""
    ld = Land3(tmp_path)
    before = origin_main(ld.fx)
    _arm_prepush(ld.fx, times=1)
    out = ld.cli("land", want="landed")
    assert out["merge_sha"] and origin_main(ld.fx) != before
    assert ld.runs() == KEPT
    ev = ld.last()
    assert (ev["decision"], ev["from_key"], ev["from_main"]) == ("carry", ld.key, before), ev
    assert (ev["carried"], ev["rerun"]) == (["review", "review-box"], ["tests"]), ev
    assert len(ld.state()["ack"]["carries"]) == 1
