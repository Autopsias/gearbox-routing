"""land-verify answers a local gate left red on a PR head that then merged on green CI.
Real git; only `gh` and the merge helper are faked (the test_land_pr fixtures)."""
import sys
from pathlib import Path
from types import SimpleNamespace


SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land  # noqa: E402
import land_pr  # noqa: E402
import test_land_pr as tp  # noqa: E402


def test_the_owner_answers_a_red_gate_after_the_pr_merged_on_green_ci(tmp_path, monkeypatch):
    """A local gate failed (a load flake), the PR merged on green CI: land-verify takes the owner's
    answer for that head only, with a note, and the plan then closes. Seen on PR 517, 2026-12-09."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates={"z-test": tp.gate("exit 1")}, plan_gates=("z-test",))
    land_pr.land_pr(iso["plan_dir"], auto=True)
    edge.merged = "c" * 40
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "pr-merged-unexpected" and "z-test" in out["brief"], out
    verify = land.CLI["land-verify"]
    assert verify(str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note=" "))["action"] == "error"
    out = verify(str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="main CI green"))
    assert out["action"] == "landed", out   # the answer continues the land, which now closes
