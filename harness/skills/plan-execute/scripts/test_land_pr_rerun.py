"""LND-14 in the PR Lane: a red gate that declares `rerun_tests` re-runs its failing ids alone.

2026-12-09: the PR Lane ran `land_gate._run_argv_gate` itself and never called `land_load.retry`,
so ten load-flaky ids cost a repair session. The gate below fails in the full run only while
BROKEN exists and the re-run (alone) passes.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _land_fixture as fix  # noqa: E402
import land_pr  # noqa: E402
from test_land_pr import gate, make, state  # noqa: E402

FULL = ('if [ -f BROKEN ]; then echo "FAILED tests/t.py::test_a[load 1] - slow"; '
        'echo "1 failed, 3 passed in 1.0s"; exit 1; fi')


def test_the_pr_lane_re_runs_a_failing_test_alone_and_records_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = tmp_path / "rerun.txt"
    rerun = {"timeout": 60, "argv": ["/bin/sh", "-c",
                                     f'echo "$@" >> {calls}; echo "1 passed in 0.1s"', "rerun"]}
    fx, iso, edge = make(tmp_path, monkeypatch,
                         gates={"marker-gate": gate(FULL, rerun_tests=rerun)})
    fix.work(iso["tree"], "BROKEN", "x\n")
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert calls.read_text().splitlines() == ["tests/t.py::test_a[load 1]"]
    rec = [g for g in state(iso["state"])["gates"] if g["gate_id"] == "marker-gate"][0]
    assert rec["outcome"] == "pass" and rec["rerun_alone"]["tests"] == ["tests/t.py::test_a[load 1]"], rec
    assert rec["load_flaky"], rec
