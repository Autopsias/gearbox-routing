"""PR Lane: a failed `acceptance-closeout` asks no model, and the high review covers the lower level.

    pytest skills/plan-execute/scripts/test_land_pr_closeout.py -q
"""
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_pr  # noqa: E402
import land_state as lst  # noqa: E402
from test_land_pr import gate, make, state  # noqa: E402


def test_a_failed_acceptance_closeout_asks_no_model(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("acceptance-closeout", "adversarial-review"),
                         gates={"acceptance-closeout": gate("exit 1"),
                                "adversarial-review": {"kind": "skill", "skill": "adversarial-review"}})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind"), out.get("failed")) == (
        "land-parked", "gate-failed", ["acceptance-closeout"]), out
    assert "land-waive" in out["brief"] and not edge.helper


def _review(level, **kw):
    env = ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]
    return gate(f"true # --level {level} --timeout 5", env_allowlist=env, **kw)


def _ran(tmp_path, monkeypatch, review_exit):
    """A land with a test gate that sorts before the review; returns (answer, gates in run order, state)."""
    log = tmp_path / "ran.txt"
    env = ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("a-suite", "llm-review-low"), gates={
        "a-suite": gate(f"echo suite >> {log}"),
        "llm-review-low": gate(f"echo review >> {log}; exit {review_exit} # llm_review_gate.py --level low --timeout 5",
                               env_allowlist=env)})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    return out, log.read_text().split(), state(iso["state"])


def test_a_failed_review_ends_the_round_before_any_test_gate(tmp_path, monkeypatch):
    """2026-12-29: a 2-minute review failed after 30 minutes of tests; its repair made them void."""
    out, ran, st = _ran(tmp_path, monkeypatch, 1)
    assert "suite" not in ran and "review" in ran and out["action"] != "landed", (out, ran)
    assert st["pr_gated"]["red"] == ["a-suite", "llm-review-low"]     # the test that did not run vouches for nothing


def test_a_passed_review_still_runs_every_test_gate(tmp_path, monkeypatch):
    out, ran, st = _ran(tmp_path, monkeypatch, 0)
    assert out["action"] == "landed" and ran == ["review", "suite"] and st["pr_gated"]["red"] == [], (out, ran)


def test_the_high_review_covers_the_lower_level_at_land(tmp_path, monkeypatch):
    own_rule = gate("true # --level low --timeout 5 --blocking-rule x",
                    env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"])
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("llm-review-low", "llm-review-medium"),
                         gates={"llm-review-low": own_rule, "llm-review-medium": _review("medium"),
                                "llm-review-high": _review("high", at_land=True)})
    # union_gates keeps the highest plan-declared level, so declare the low one on its own too.
    monkeypatch.setattr(lst, "union_gates", lambda manifest: ["llm-review-low", "llm-review-medium"])
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    st = state(iso["state"])
    assert st["covered"] == {"llm-review-medium": "llm-review-high"}
    assert sorted(g["gate_id"] for g in st["gates"]) == ["llm-review-high", "llm-review-low"]


def test_a_gate_that_the_full_suite_covers_does_not_run_again(tmp_path, monkeypatch):
    """56 repeats of 468 minutes in four weeks found nothing that ci-check missed (owner decision B1)."""
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("part",),
                         gates={"part": gate("exit 1", land_covered_by="whole"), "whole": gate("true", at_land=True)})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    st = state(iso["state"])
    assert st["covered"] == {"part": "whole"} and [g["gate_id"] for g in st["gates"]] == ["whole"]


def test_a_red_covering_gate_still_stops_the_merge(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("part",),
                         gates={"part": gate("true", land_covered_by="whole"), "whole": gate("exit 1", at_land=True)})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "land-parked" and out.get("failed") == ["whole"] and not edge.helper, out


def test_closed_closeout_checkpoint_does_not_park_auto_land(tmp_path, monkeypatch):
    import json
    import auto_land_guards as alg

    def _set_status(pdir: Path, sid: str, status: str) -> None:
        (pdir / "PLAN.html").write_text(
            f'<!-- ARTICLE:{sid}:BEGIN -->\n<article id="{sid}" data-status="{status}"></article>\n'
            f'<!-- ARTICLE:{sid}:END -->\n',
            encoding="utf-8",
        )

    fx, iso, edge = make(tmp_path, monkeypatch)
    plan_dir = Path(iso["plan_dir"])
    _set_status(plan_dir, "s01", "DONE")
    co_dir = plan_dir / "_closeouts"
    co_dir.mkdir(exist_ok=True)
    co = {
        "session": "s01",
        "result": "DONE",
        "human_checkpoint_reason": "owner picked option 1",
        "_persisted_at": "2026-12-20T13:30:00+00:00",
    }
    (co_dir / "s01.json").write_text(json.dumps(co), encoding="utf-8")
    # Unacknowledged closeout checkpoint still parks fail-closed.
    hit = alg._scan_manifest_rails(plan_dir)
    assert hit is not None and hit[0] == "auto-land-checkpoint-open", hit
    # An older event before _persisted_at still parks fail-closed.
    ndjson = plan_dir / "run.ndjson"
    ndjson.write_text(
        json.dumps({"ts": "2026-12-20T13:00:00+00:00", "event": "mark_done", "session_ids": ["s01"]}) + "\n",
        encoding="utf-8",
    )
    hit_old = alg._scan_manifest_rails(plan_dir)
    assert hit_old is not None and hit_old[0] == "auto-land-checkpoint-open", hit_old
    # A checkpoint_approved or mark_done event at/after _persisted_at on a DONE session clears it.
    with ndjson.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": "2026-12-20T13:46:09+00:00", "event": "mark_done", "session_ids": ["s01"]}) + "\n")
    assert alg._scan_manifest_rails(plan_dir) is None
    # Same for checkpoint_approved.
    ndjson.write_text(
        json.dumps({"ts": "2026-12-20T13:46:09+00:00", "event": "checkpoint_approved", "session_ids": ["s01"]}) + "\n",
        encoding="utf-8",
    )
    assert alg._scan_manifest_rails(plan_dir) is None
    # A session still in AWAITS_REVIEW stays parked even if an event exists.
    _set_status(plan_dir, "s01", "AWAITS_REVIEW")
    hit_review = alg._scan_manifest_rails(plan_dir)
    assert hit_review is not None and hit_review[0] == "auto-land-checkpoint-open", hit_review


def test_pr_ready_names_the_way_forward_when_auto_would_refuse(tmp_path, monkeypatch):
    """2026-12-20 and 2026-12-24: the owner said yes, and the only named next step refused the merge."""
    fx, iso, edge = make(tmp_path, monkeypatch)
    monkeypatch.setattr(land_pr.alg, "pre_publish_check", lambda *a: ("auto-land-test-guard", "test changed", "rail"))
    out = land_pr.land_pr(iso["plan_dir"], auto=False)
    assert out["action"] == "pr-ready" and "auto-land-test-guard: test changed" in out["message"], out
    assert "run.py finish" in out["message"] and "land again with --auto" not in out["message"], out
