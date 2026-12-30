"""A failed `acceptance-closeout` stops the land before any model review; `land-waive` passes it.

Real git, real `run.py land` (Local Lane), the real gate script.

    pytest skills/plan-execute/scripts/test_land_waive.py -q
"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import acceptance_closeout_gate as acg  # noqa: E402
from _land_fixture import build_repo, isolate, run_cli, work  # noqa: E402

GATES = {
    "acceptance-closeout": {"kind": "argv", "argv": [sys.executable, str(SCRIPTS / "acceptance_closeout_gate.py")],
                            "cwd": ".", "timeout": 60,
                            "env_allowlist": ["PLAN_EXECUTE_PLAN_DIR", "PLAN_EXECUTE_SESSION"]},
    "adversarial-review": {"kind": "skill", "skill": "adversarial-review"},
}
ENDED = '<!-- ARTICLE:s01:BEGIN --><article data-status="DONE"></article><!-- ARTICLE:s01:END -->\n'
PROMPT = "# s01\n\nAcceptance criteria:\n1. It works.\n2. It is fast.\n"


def _plan(tmp_path):
    fx = build_repo(tmp_path, gates=GATES, plan_gates=("acceptance-closeout", "adversarial-review"))
    plan_dir = fx["plans"]["plan-a"]
    manifest = json.loads((plan_dir / "manifest.json").read_text())
    manifest["sessions"][0]["acceptance_review"] = True
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    for rel, text in (("PLAN.html", ENDED), ("sessions/s01.prompt.md", PROMPT),
                      ("_evidence/acceptance-review.md", "CLOSEOUT: PARTIAL\nC1: ACHIEVED\nC2: GAP\n")):
        (plan_dir / rel).parent.mkdir(exist_ok=True)
        (plan_dir / rel).write_text(text)
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    return plan_dir


def _waive(plan_dir, criterion, words):
    path = plan_dir.parent.parent / "words.txt"
    path.write_text(words)
    return run_cli("land-waive", plan_dir, "--criterion", str(criterion), "--words-file", path)


def test_a_failed_closeout_parks_before_any_review_and_a_waiver_lets_it_pass(tmp_path):
    plan_dir = _plan(tmp_path)
    out = run_cli("land", plan_dir)[1]
    assert (out["action"], out.get("kind"), out.get("failed")) == ("land-parked", "gate-failed",
                                                                  ["acceptance-closeout"]), out
    assert "land-waive" in out["brief"] and "set the closeout" not in out["brief"]

    assert _waive(plan_dir, 2, "  \n")[1]["action"] == "error"          # empty words
    assert _waive(plan_dir, 1, "fine")[1]["action"] == "error"           # ACHIEVED: nothing to waive
    words = "I accept the gap: \"speed\" comes later.\n"
    waived = _waive(plan_dir, 2, words)[1]
    assert (waived["action"], waived["verdict"], waived["words"]) == ("land-waived", "GAP", words), waived

    out = run_cli("land", plan_dir)[1]
    assert (out["action"], out.get("skill")) == ("invoke-skill", "adversarial-review"), out


def test_a_waiver_holds_only_for_the_verdict_it_was_recorded_against(tmp_path):
    plan_dir = _plan(tmp_path)
    run_cli("land", plan_dir)
    assert _waive(plan_dir, 2, "accepted")[1]["action"] == "land-waived"
    (plan_dir / "_evidence" / "acceptance-review.md").write_text(
        "CLOSEOUT: PARTIAL\nC1: ACHIEVED\nC2: NOT ACHIEVED\n")
    out = run_cli("land", plan_dir)[1]
    assert out.get("failed") == ["acceptance-closeout"] and "its waiver accepted GAP" in out["brief"], out


def test_a_waiver_does_not_survive_a_changed_criterion(tmp_path):
    plan_dir = _plan(tmp_path)
    run_cli("land", plan_dir)
    assert _waive(plan_dir, 2, "accepted")[1]["action"] == "land-waived"
    (plan_dir / "sessions" / "s01.prompt.md").write_text(PROMPT.replace("It is fast.", "It loses no data."))
    out = run_cli("land", plan_dir)[1]
    assert out.get("failed") == ["acceptance-closeout"] and "record a new one" in out["brief"], out


def test_a_waiver_that_land_waive_did_not_record_is_ignored(tmp_path):
    """Every session writes in `_evidence/`, so a row there alone is not the owner's word."""
    plan_dir = _plan(tmp_path)
    row = {"criterion": 2, "verdict": "GAP", "criterion_sha256": acg.criterion_sha(PROMPT, 2), "words": "fine by me"}
    waivers = plan_dir / "_evidence" / "acceptance-waivers.json"
    waivers.write_text(json.dumps({"waivers": [row]}))
    out = run_cli("land", plan_dir)[1]
    assert out.get("failed") == ["acceptance-closeout"] and "`run.py land-waive` did not record it" in out["brief"], out

    assert _waive(plan_dir, 2, "accepted")[1]["action"] == "land-waived"
    waivers.write_text(waivers.read_text().replace("accepted", "accepted, and all that comes"))
    out = run_cli("land", plan_dir)[1]                                    # other words than the owner's
    assert out.get("failed") == ["acceptance-closeout"], out


def test_one_real_waiver_does_not_carry_a_forged_one(tmp_path):
    """`land-waive` keeps the rows it recorded before, and it reads them from its own store only."""
    plan_dir = _plan(tmp_path)
    (plan_dir / "_evidence" / "acceptance-review.md").write_text("CLOSEOUT: PARTIAL\nC1: GAP\nC2: GAP\n")
    waivers = plan_dir / "_evidence" / "acceptance-waivers.json"
    waivers.write_text(json.dumps({"waivers": [{"criterion": 1, "verdict": "GAP", "words": "fine by me",
                                                "criterion_sha256": acg.criterion_sha(PROMPT, 1)}]}))
    assert _waive(plan_dir, 2, "accepted")[1]["action"] == "land-waived"
    assert [r["criterion"] for r in json.loads(waivers.read_text())["waivers"]] == [2]
    out = run_cli("land", plan_dir)[1]
    assert out.get("failed") == ["acceptance-closeout"] and "criterion 1 is GAP" in out["brief"], out
    assert _waive(plan_dir, 1, "this one too")[1]["action"] == "land-waived"      # control: both are the owner's
    assert run_cli("land", plan_dir)[1]["action"] == "invoke-skill"


@pytest.mark.parametrize("page", [ENDED.replace("DONE", "DOING"), "<html>no session here</html>", None])
def test_a_waiver_is_refused_while_a_session_runs_or_its_status_is_unknown(tmp_path, page):
    plan_dir = _plan(tmp_path)
    (plan_dir / "PLAN.html").unlink()
    if page:
        (plan_dir / "PLAN.html").write_text(page)
    out = _waive(plan_dir, 2, "accepted")[1]
    assert out["action"] == "error" and "session s01 still runs" in out["message"], out
    assert not (plan_dir / "_evidence" / "acceptance-waivers.json").exists()


def _status(plan_dir):
    import article_block as ab
    return ab.read_all_statuses((plan_dir / "PLAN.html").read_text())["s01"]


def test_the_acceptance_session_closes_with_the_last_waiver_and_not_before(tmp_path):
    """2026-12-29: the session stayed PARTIAL, so the runner asked to dispatch it again after the merge."""
    plan_dir = _plan(tmp_path)
    (plan_dir / "PLAN.html").write_text(
        '<!-- ARTICLE:s01:BEGIN --><article id="s01" data-status="PARTIAL" data-updated="2026-12-29">'
        '<span class="pill status-PARTIAL">PARTIAL</span><div class="notes-content"></div></article><!-- ARTICLE:s01:END -->\n')
    (plan_dir / "_evidence" / "acceptance-review.md").write_text("CLOSEOUT: PARTIAL\nC1: GAP\nC2: GAP\n")
    first = _waive(plan_dir, 2, "accepted")[1]
    assert (first["action"], first["session_closed"], _status(plan_dir)) == ("land-waived", False, "PARTIAL"), first
    last = _waive(plan_dir, 1, "this one too")[1]
    assert (last["action"], last["session_closed"], _status(plan_dir)) == ("land-waived", True, "DONE"), last
