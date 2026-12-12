"""Tests for ``land_bench.py``, ``land_bench_render.py``, and ``land_speed_report.py``.

    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 scripts/pytest-m -q skills/plan-execute/scripts/test_land_bench.py
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import land_bench as lb  # noqa: E402
import land_bench_render as lbr  # noqa: E402
import land_speed_report as lsr  # noqa: E402


def _repo_root() -> Path:
    cp = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(SCRIPTS), capture_output=True, text=True, check=True, timeout=30,
    )
    return Path(cp.stdout.strip())


def _sample_ok_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "status": "OK",
        "old_ref": lb.PRE_CHANGE_OLD_REF, "old_sha": lb.PRE_CHANGE_OLD_REF,
        "new_ref": "HEAD", "new_sha": "cafebabe5678",
        "params": {"R": 60.0, "C": 120.0, "S": 60.0, "L": 30.0, "runs": 3},
        "caveat": lb.CAVEAT,
        "medians": {
            "clean_old_s": 190.0, "clean_new_s": 189.0, "clean_delta_s": -1.0,
            "failed_review_old_s": 185.0, "failed_review_new_s": 63.0, "failed_review_saved_s": 122.0,
        },
        "sensitivity": {"threshold_s": 105.0, "saved_s": 122.0, "passed": True},
        "load_flags": [],
        "counts": {"errors": 0, "skips": 0, "timeouts": 0},
        "runs": {"clean": {"old": [], "new": []}, "failed_review": {"old": [], "new": []}},
    }
    data.update(overrides)
    return data


def test_land_bench_tiny_both_refs_and_speed_report(tmp_path):
    """Tiny 1 s stub run proves the harness runs both old and new refs, checks
    gate traces, writes JSON + PNG, and feeds ``land_speed_report.py``."""
    repo_root = _repo_root()
    old_ref = lb._default_old_ref(repo_root)
    assert old_ref == lb.PRE_CHANGE_OLD_REF

    nd_dir = tmp_path / "ndjson"
    out_json = tmp_path / "land-bench.json"
    out_png = tmp_path / "land-bench.png"

    data = lb.run_benchmark(
        repo_root, old_ref, "HEAD", runs=1,
        review_s=1.0, remote_s=1.0, local_s=0.3, review_gate_s=1.0,
        save_ndjson_dir=nd_dir,
    )
    out_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    rendered = lb.render_png(data, out_png)

    assert data["status"] == "OK", data
    assert data["counts"]["errors"] == 0
    assert data["counts"]["timeouts"] == 0
    assert rendered.is_file() and rendered.stat().st_size > 0
    assert "no network" in data["caveat"]

    # Clean path: both arms ran all 4 gates and pushed feature commit to bare remote.
    for arm in ("old", "new"):
        run = data["runs"]["clean"][arm][0]
        assert run["ok"] is True, run
        assert run["push_verified"] is True, run
        for gid in lb.ALL_GATES:
            assert run["gate_trace"][gid]["started"] is True
            assert run["gate_trace"][gid]["exit"] == 0
            assert run["gate_trace"][gid]["accepted_by"] == "land"

    # Failed-review path: old ref ran all argv gates (gate-failed); new ref started none (skill-gate-failed).
    old_fail = data["runs"]["failed_review"]["old"][0]
    new_fail = data["runs"]["failed_review"]["new"][0]
    assert old_fail["ok"] is True, old_fail
    assert old_fail["kind"] == "gate-failed"
    assert new_fail["ok"] is True, new_fail
    assert new_fail["kind"] == "skill-gate-failed"
    for gid in lb.ARGV_GATES:
        assert old_fail["gate_trace"][gid]["started"] is True
        assert old_fail["gate_trace"][gid]["accepted_by"] == "land"
        assert new_fail["gate_trace"][gid]["started"] is False
        assert new_fail["gate_trace"][gid]["exit"] is None
        assert new_fail["gate_trace"][gid]["accepted_by"] == "none"

    # land_speed_report on new-ref fixture ndjson files finds eligible clean + failed runs.
    nd_files = sorted(nd_dir.glob("*.ndjson"))
    assert len(nd_files) == 2
    report = lsr.analyze(nd_files)
    assert report["metrics"]["clean_path_s"]["eligible"] == 1
    assert report["metrics"]["failed_review_s"]["eligible"] == 1
    assert report["metrics"]["answer_to_park_s"]["eligible"] == 1
    assert report["metrics"]["review_time_s"]["eligible"] == 2
    txt = lsr.format_report(report)
    assert "(eligible=1)" in txt


def test_verdict_and_html_conditioned_on_measured_data():
    """Decision card never claims gains or picks Merge when data does not support it."""
    ok_v = lbr.evaluate_verdict(_sample_ok_data())
    assert ok_v["can_merge"] is True
    assert ok_v["pick"] == "Option 1 — Merge"

    # Clean path +300s regression must NOT pick Merge or claim 'no clean regression'.
    reg = _sample_ok_data()
    reg["medians"]["clean_delta_s"] = 300.0
    reg_v = lbr.evaluate_verdict(reg)
    reg_html = lbr.build_html(reg)
    assert reg_v["can_merge"] is False
    assert "Option 2" in reg_v["pick"]
    assert "no clean regression" not in reg_html
    assert "+300.0s" in reg_html

    # Failed sensitivity must NOT claim fast-fail saves or burns ~Xs.
    bad_sens = _sample_ok_data()
    bad_sens["medians"]["failed_review_saved_s"] = 2.0
    bad_sens["sensitivity"] = {"threshold_s": 105.0, "saved_s": 2.0, "passed": False}
    sens_v = lbr.evaluate_verdict(bad_sens)
    sens_html = lbr.build_html(bad_sens)
    assert sens_v["can_merge"] is False
    assert "fast-fail saves" not in sens_html
    assert "burns ~2s" not in sens_html

    # Runs < 3 or timeouts > 0 must NOT pick Merge.
    low_runs = _sample_ok_data()
    low_runs["params"]["runs"] = 1
    assert lbr.evaluate_verdict(low_runs)["can_merge"] is False

    with_to = _sample_ok_data()
    with_to["counts"]["timeouts"] = 1
    assert lbr.evaluate_verdict(with_to)["can_merge"] is False


def test_timeout_not_blocked_and_real_refusal_counts_skips(monkeypatch, tmp_path):
    """Old-arm timeout/crash produces FAILED (not BLOCKED); real refusal produces BLOCKED with skips."""
    def fake_timeout(scripts_dir, argv, env, timeout):
        return 124, {"action": "timeout", "message": "timed out after 300s"}, True

    monkeypatch.setattr(lb, "_run_py", fake_timeout)
    rec = lb.run_single(
        SCRIPTS, arm="old", path="clean", run_index=1,
        review_s=0.1, remote_s=0.1, cpu_iters=1000, review_gate_s=0.1,
    )
    assert rec["ok"] is False
    assert rec["timed_out"] is True
    assert rec["refused"] is False

    # Crash (unparsed stdout, no action key) is also NOT a refusal.
    monkeypatch.setattr(lb, "_run_py", lambda s, a, e, t: (1, {"_stderr": "Traceback"}, False))
    rec_crash = lb.run_single(
        SCRIPTS, arm="old", path="clean", run_index=1,
        review_s=0.1, remote_s=0.1, cpu_iters=1000, review_gate_s=0.1,
    )
    assert rec_crash["ok"] is False
    assert rec_crash["refused"] is False

    # Real refusal (parsed land action) sets refused=True, and run_benchmark computes skips.
    refused_rec = {
        "arm": "old", "path": "clean", "run": 1, "ok": False, "refused": True,
        "refusal": "LAND PARKED — unsupported fixture", "wall_s": 0.2,
        "load": {"load_1m": 1.0}, "timed_out": False, "action": "land-parked",
        "kind": "unsupported", "gate_trace": {}, "push_verified": None, "errors": ["fixture refused"],
    }
    monkeypatch.setattr(lb, "run_single", lambda *a, **kw: refused_rec)
    res = lb.run_benchmark(_repo_root(), lb.PRE_CHANGE_OLD_REF, "HEAD", runs=3,
                           review_s=0.1, remote_s=0.1, local_s=0.1, review_gate_s=0.1)
    assert res["status"] == "BLOCKED"
    assert res["counts"] == {"errors": 1, "skips": 11, "timeouts": 0}
    html = lbr.build_html(res)
    assert "Errors: 1" in html and "Skips: 11" in html and "Timeouts: 0" in html


def test_render_png_unlinks_stale_and_falls_back_without_pillow(monkeypatch, tmp_path):
    """When Chrome is missing or fails, stale PNG is unlinked and HTML is written with counts."""
    out_png = tmp_path / "out.png"
    out_png.write_bytes(b"STALE_PNG_BYTES")
    monkeypatch.setattr(lbr.rv, "_find_chrome", lambda: None)

    data = _sample_ok_data(status="FAILED", counts={"errors": 3, "skips": 0, "timeouts": 2})
    written = lbr.render_png(data, out_png)

    assert not out_png.exists(), "stale PNG must be removed on fallback"
    assert written == out_png.with_suffix(".html")
    text = written.read_text(encoding="utf-8")
    assert "Errors: 3" in text and "Timeouts: 2" in text


def test_cleanup_worktree_unlocks_locked_entry(tmp_path):
    """``_cleanup_worktree`` unlocks and removes a locked worktree with zero orphans."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (["init", "-q", "-b", "main", "."], ["config", "user.email", "t@e.com"],
                ["config", "user.name", "T"]):
        lb._git(cmd, repo)
    (repo / "f.txt").write_text("hi\n", encoding="utf-8")
    lb._git(["add", "f.txt"], repo)
    lb._git(["commit", "-q", "-m", "init"], repo)

    base = tmp_path / "wt-base"
    wt = base / "wt"
    lb._git(["worktree", "add", "--detach", str(wt), "HEAD"], repo)
    lb._git(["worktree", "lock", str(wt)], repo)

    lb._cleanup_worktree(repo, wt, base)
    assert not base.exists()
    porcelain = lb._git(["worktree", "list", "--porcelain"], repo)
    assert str(wt) not in porcelain


def test_gate_trace_checks_old_kind_skill_state_and_feature_commit(tmp_path):
    """Trace validation rejects wrong old-arm kind, unrecorded skill state, and wrong push commit."""
    # _read_gate_trace derives skill exit from land.json, not hard-coded values.
    missing_skill = lb._read_gate_trace(tmp_path / "none.ndjson", {}, skill_starts=1)
    assert missing_skill["adversarial-review"]["exit"] is None
    assert missing_skill["adversarial-review"]["accepted_by"] == "none"

    fail_skill = lb._read_gate_trace(
        tmp_path / "none.ndjson", {"skill_gates": {"adversarial-review": {"outcome": "fail"}}}, skill_starts=1,
    )
    assert fail_skill["adversarial-review"]["exit"] == 1
    assert fail_skill["adversarial-review"]["accepted_by"] == "land"

    # Old arm failed_review must require kind == 'gate-failed' (reject 'push-rejected').
    old_fail_trace = {
        "adversarial-review": {"started": True, "exit": 1, "accepted_by": "land", "start_count": 1},
        "ci-stub": {"started": True, "exit": 0, "accepted_by": "land", "start_count": 1},
        "llm-review-stub": {"started": True, "exit": 0, "accepted_by": "land", "start_count": 1},
        "local-stub": {"started": True, "exit": 0, "accepted_by": "land", "start_count": 1},
    }
    assert lb.validate_gate_trace("old", "failed_review", "land-parked", "gate-failed", old_fail_trace) == []
    errs = lb.validate_gate_trace("old", "failed_review", "land-parked", "push-rejected", old_fail_trace)
    assert any("gate-failed" in e for e in errs), errs

    # _verify_push rejects a remote main that moved to an unrelated commit without feature_sha.
    origin, proj = tmp_path / "origin.git", tmp_path / "proj"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, timeout=30)
    proj.mkdir()
    for cmd in (["init", "-q", "-b", "main", "."], ["config", "user.email", "t@e.com"],
                ["config", "user.name", "T"], ["remote", "add", "origin", str(origin)]):
        lb._git(cmd, proj)
    (proj / "a.txt").write_text("base\n", encoding="utf-8")
    lb._git(["add", "a.txt"], proj)
    lb._git(["commit", "-q", "-m", "base"], proj)
    lb._git(["push", "-q", "-u", "origin", "main"], proj)
    base_sha = lb._git(["rev-parse", "refs/heads/main"], origin)

    # Create feature commit on side branch, then push a DIFFERENT commit to main.
    lb._git(["checkout", "-q", "-b", "feat"], proj)
    (proj / "feat.txt").write_text("f\n", encoding="utf-8")
    lb._git(["add", "feat.txt"], proj)
    lb._git(["commit", "-q", "-m", "feat"], proj)
    feat_sha = lb._git(["rev-parse", "HEAD"], proj)

    lb._git(["checkout", "-q", "main"], proj)
    (proj / "other.txt").write_text("o\n", encoding="utf-8")
    lb._git(["add", "other.txt"], proj)
    lb._git(["commit", "-q", "-m", "other"], proj)
    lb._git(["push", "-q", "origin", "main"], proj)
    assert lb._verify_push(origin, base_sha, feat_sha) is False

    # Merging feat and pushing makes _verify_push return True.
    lb._git(["merge", "-q", "--no-ff", "feat", "-m", "merge feat"], proj)
    lb._git(["push", "-q", "origin", "main"], proj)
    assert lb._verify_push(origin, base_sha, feat_sha) is True


def test_land_speed_report_excludes_parked_from_clean_and_marks_old_ineligible(tmp_path):
    """Parked lands are excluded from clean_path_s; old-ref events are ineligible."""
    new_nd = tmp_path / "new.ndjson"
    new_events = [
        {"ts": "2026-12-07T10:00:00Z", "event": "plan_land_attempt_start", "slug": "p1", "attempt_id": "a1"},
        {"ts": "2026-12-07T10:00:02Z", "event": "plan_land_review_requested", "slug": "p1", "review_id": "r1"},
        {"ts": "2026-12-07T10:01:02Z", "event": "plan_land_gate_recorded", "slug": "p1", "review_id": "r1", "outcome": "pass"},
        {"ts": "2026-12-07T10:03:00Z", "event": "plan_land_awaits_review", "slug": "p1", "review_id": "r1"},
        # p2: failed review
        {"ts": "2026-12-07T10:10:00Z", "event": "plan_land_attempt_start", "slug": "p2", "attempt_id": "a2"},
        {"ts": "2026-12-07T10:10:01Z", "event": "plan_land_review_requested", "slug": "p2", "review_id": "r2"},
        {"ts": "2026-12-07T10:11:01Z", "event": "plan_land_gate_recorded", "slug": "p2", "review_id": "r2", "outcome": "fail"},
        {"ts": "2026-12-07T10:11:03Z", "event": "plan_land_parked", "slug": "p2", "review_id": "r2", "kind": "skill-gate-failed"},
        # p3: parked for 5 hours before awaits_review — must NOT inflate clean_path_s!
        {"ts": "2026-12-07T10:00:00Z", "event": "plan_land_attempt_start", "slug": "p3", "attempt_id": "a3"},
        {"ts": "2026-12-07T10:00:01Z", "event": "plan_land_review_requested", "slug": "p3", "review_id": "r3"},
        {"ts": "2026-12-07T10:06:00Z", "event": "plan_land_parked", "slug": "p3", "review_id": "r3", "kind": "gate-failed"},
        {"ts": "2026-12-07T15:10:00Z", "event": "plan_land_awaits_review", "slug": "p3", "review_id": "r3"},
    ]
    new_nd.write_text("\n".join(json.dumps(e) for e in new_events) + "\n", encoding="utf-8")

    old_nd = tmp_path / "old.ndjson"
    old_events = [
        {"ts": "2026-12-07T09:00:00Z", "event": "plan_land_gate_recorded", "slug": "old1", "outcome": "pass"},
        {"ts": "2026-12-07T09:02:00Z", "event": "plan_land_awaits_review", "slug": "old1"},
    ]
    old_nd.write_text("\n".join(json.dumps(e) for e in old_events) + "\n", encoding="utf-8")

    rep = lsr.analyze([new_nd, old_nd])
    assert rep["ineligible_events"] == 2
    assert rep["parked_before_awaits"] == 1
    assert rep["metrics"]["clean_path_s"] == {"median_s": 180.0, "eligible": 1, "values_s": [180.0]}
    assert rep["metrics"]["failed_review_s"] == {"median_s": 62.0, "eligible": 1, "values_s": [62.0]}
    assert rep["metrics"]["answer_to_park_s"] == {"median_s": 2.0, "eligible": 1, "values_s": [2.0]}
    assert rep["metrics"]["review_time_s"] == {"median_s": 60.0, "eligible": 2, "values_s": [60.0, 60.0]}
    assert "Parked-before-awaits excluded: 1" in lsr.format_report(rep)


def _mk_run(arm: str, path: str, run: int, wall_s: float, *, ok: bool = True,
            timed_out: bool = False, refused: bool = False, refusal: str | None = None) -> dict[str, Any]:
    return {
        "arm": arm, "path": path, "run": run, "ok": ok, "refused": refused, "refusal": refusal,
        "wall_s": wall_s, "load": {"load_1m": 2.0}, "timed_out": timed_out,
        "action": "land-parked" if refused else ("timeout" if timed_out else "land-awaits-review"),
        "kind": None, "gate_trace": {}, "push_verified": None, "errors": [] if ok else ["failed"],
    }


def test_blocked_after_timeouts_counts_all_runs_exits_nonzero_and_bounds_refusal(monkeypatch, tmp_path):
    """BLOCKED after earlier timeouts counts all errors/timeouts/skips, exits non-zero, and bounds refusal."""
    long_refusal = "\n".join(f"refusal detail line {i}" for i in range(70))

    def fake_run_single(scripts_dir, *, arm, path, run_index, **kw):
        if path == "clean" and arm == "old":
            return _mk_run(arm, path, run_index, 190.0, ok=True)
        if path == "clean" and arm == "new":
            return _mk_run(arm, path, run_index, 300.0, ok=False, timed_out=True)
        return _mk_run(arm, path, run_index, 0.3, ok=False, refused=True, refusal=long_refusal)

    monkeypatch.setattr(lb, "run_single", fake_run_single)
    out_json, out_png = tmp_path / "blocked.json", tmp_path / "blocked.png"
    rc = lb.main([
        "--repo-root", str(_repo_root()), "--old-ref", lb.PRE_CHANGE_OLD_REF, "--new-ref", "HEAD",
        "--runs", "3", "-R", "1", "-C", "1", "-S", "0.1", "-L", "1",
        "--out-json", str(out_json), "--out-png", str(out_png),
    ])
    assert rc != 0
    res = json.loads(out_json.read_text(encoding="utf-8"))
    assert res["status"] == "BLOCKED"
    assert res["counts"] == {"errors": 4, "skips": 5, "timeouts": 3}
    assert res["sensitivity"]["passed"] is False
    assert res["medians"]["clean_new_s"] is None and res["medians"]["clean_delta_s"] is None

    html = lbr.build_html(res)
    assert "Errors: 4" in html and "Skips: 5" in html and "Timeouts: 3" in html
    assert html.index("Errors: 4") < html.index("<pre")
    assert "more lines truncated" in html and "refusal detail line 69" not in html
    assert "Recorded runs" in html and "TIMEOUT" in html and "REFUSED" in html
    assert out_png.is_file() or out_png.with_suffix(".html").is_file()

    # Pure refusal with zero prior errors/timeouts still exits 0.
    pure = _sample_ok_data(
        status="BLOCKED", refusal="unsupported", counts={"errors": 1, "skips": 11, "timeouts": 0},
        runs={"clean": {"old": [_mk_run("old", "clean", 1, 0.2, ok=False, refused=True, refusal="unsupported")], "new": []},
              "failed_review": {"old": [], "new": []}},
    )
    assert lb._exit_code(pure) == 0


def test_failed_runs_invalidate_medians_sensitivity_and_claims(monkeypatch):
    """Failed runs in failed_review or clean arms invalidate medians, sensitivity, and all gain/regression claims."""
    def crash_failed_review(scripts_dir, *, arm, path, run_index, **kw):
        if path == "failed_review" and arm == "new":
            return _mk_run(arm, path, run_index, 0.5, ok=False)
        return _mk_run(arm, path, run_index, 185.0 if path == "failed_review" else 190.0, ok=True)

    monkeypatch.setattr(lb, "run_single", crash_failed_review)
    res_fr = lb.run_benchmark(_repo_root(), lb.PRE_CHANGE_OLD_REF, "HEAD", runs=3,
                              review_s=60.0, remote_s=120.0, local_s=0.1, review_gate_s=30.0)
    assert res_fr["status"] == "FAILED"
    assert res_fr["counts"] == {"errors": 3, "skips": 0, "timeouts": 0}
    assert res_fr["medians"]["failed_review_new_s"] is None
    assert res_fr["medians"]["failed_review_saved_s"] is None
    assert res_fr["sensitivity"]["passed"] is False and res_fr["sensitivity"]["saved_s"] is None
    assert lb._exit_code(res_fr) == 1
    html_fr = lbr.build_html(res_fr)
    assert ">PASS<" not in html_fr and ">FAIL<" in html_fr
    assert "fast-fail saves" not in html_fr and "no clean regression" not in html_fr and "burns ~" not in html_fr

    def crash_clean(scripts_dir, *, arm, path, run_index, **kw):
        if path == "clean" and arm == "new":
            return _mk_run(arm, path, run_index, 0.5, ok=False)
        wall = 63.0 if (path == "failed_review" and arm == "new") else 185.0
        return _mk_run(arm, path, run_index, wall, ok=True)

    monkeypatch.setattr(lb, "run_single", crash_clean)
    res_cl = lb.run_benchmark(_repo_root(), lb.PRE_CHANGE_OLD_REF, "HEAD", runs=3,
                              review_s=60.0, remote_s=120.0, local_s=0.1, review_gate_s=30.0)
    assert res_cl["status"] == "FAILED"
    assert res_cl["medians"]["clean_new_s"] is None and res_cl["medians"]["clean_delta_s"] is None
    assert res_cl["sensitivity"]["passed"] is False
    html_cl = lbr.build_html(res_cl)
    assert ">PASS<" not in html_cl and ">FAIL<" in html_cl
    assert "fast-fail saves" not in html_cl and "no clean regression" not in html_cl and "burns ~" not in html_cl
