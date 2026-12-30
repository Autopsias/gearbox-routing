"""Tests for RL-02 (default two-lane auto-land, pre-publish/pre-merge guards, hygiene, transient retry)
and RL-03 (land-review self-repair and cause-tagged auto on-box Claude verifier)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO_SCRIPTS = SCRIPTS.parents[2] / "scripts"
for _p in (str(SCRIPTS), str(REPO_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _land_fixture as fix  # noqa: E402
import auto_land as al  # noqa: E402
import auto_policy as ap  # noqa: E402
import land  # noqa: E402
import land_gate as lgt  # noqa: E402
import land_pr as lp  # noqa: E402
import land_pr_repair as lpr  # noqa: E402
import land_route as lrt  # noqa: E402
import land_state as lst  # noqa: E402
import merge_when_green as mwg  # noqa: E402
import test_land_local as tl  # noqa: E402
import test_land_pr as tp  # noqa: E402
import verifier_park as vpk  # noqa: E402


def _args(**kw):
    return SimpleNamespace(**{"auto": False, "two_lane": False, "no_auto_land": False, "cost_report": None, **kw})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(lrt.ENV, raising=False)


def _legacy_spy(monkeypatch):
    calls = []
    monkeypatch.setattr(land, "land", lambda p, **kw: calls.append(kw) or {"action": "land-awaits-review"})
    return calls


# --- 1. Default two-lane activation, non---auto OFF, --no-auto-land, standalone land.py flags ---

def test_auto_activates_two_lane_by_default_for_pr_and_local(tmp_path, monkeypatch):
    fx_pr, iso_pr, _ = tp.make(tmp_path / "pr", monkeypatch)
    calls = _legacy_spy(monkeypatch)
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _args(auto=True))
    assert out_pr["action"] == "landed" and tp.state(iso_pr["state"])["lane"] == "pr" and not calls

    fx_loc, iso_loc = tl.make(tmp_path / "loc")
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _args(auto=True))
    assert out_loc["action"] == "landed" and tp.state(iso_loc["state"])["lane"] == "local"
    assert fix.origin_main(fx_loc) == out_loc["merge_sha"]


def test_non_auto_defaults_to_two_lane_pr_ready_and_legacy_opt_out_stays_available(tmp_path, monkeypatch):
    _, iso, edge = tp.make(tmp_path / "default", monkeypatch)
    calls = _legacy_spy(monkeypatch)
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=False))
    assert out["action"] == "pr-ready" and not calls and edge.merged is None

    _, iso2, edge2 = tp.make(tmp_path / "legacy", monkeypatch)
    out_leg = land.CLI["land"](str(iso2["plan_dir"]), _args(auto=False, legacy_land=True))
    assert out_leg["action"] == "land-awaits-review" and len(calls) == 1 and not edge2.gh_calls


def test_no_auto_land_overrides_and_clears_persisted_auto_on_resume(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    # Start two-lane with --auto but park before merge so land.json persists auto=True, lane="pr"
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st = {**lst.new_state(ctx), "lane": "pr", "auto": True, "state": "pr-ready"}
    lst.save(plan_dir, ctx, st)
    out = land.CLI["land-resume"](plan_dir, _args(auto=False, no_auto_land=True))
    assert out["action"] == "pr-ready", out
    saved = tp.state(iso["state"])
    assert saved["auto"] is False


def test_standalone_land_cli_parses_no_auto_land_dest(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setitem(land.CLI, "land", lambda p, a: seen.setdefault("land", a) or {"action": "ok"})
    monkeypatch.setitem(land.CLI, "land-resume", lambda p, a: seen.setdefault("resume", a) or {"action": "ok"})
    land._cli(["land", str(tmp_path), "--auto", "--no-auto-land"])
    land._cli(["land-resume", str(tmp_path), "--no-auto-land"])
    assert seen["land"].no_auto_land is True and seen["land"].auto is True
    assert seen["resume"].no_auto_land is True and seen["resume"].auto is None


# --- 2. Pre-publish checks BEFORE _publish ---

def _plan_commit(iso, rel_path: str, content: str) -> None:
    tree = Path(iso["tree"])
    target = tree / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    fix.git(["add", rel_path], tree)
    fix.git(["commit", "-m", f"update {rel_path}"], tree)


def _pr_created(edge) -> bool:
    return any(len(c) >= 3 and c[1] == "pr" and c[2] == "create" for c in edge.gh_calls)


def test_pre_publish_blocks_guards_irreversible_before_publish(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    mpath = iso["plan_dir"] / "manifest.json"
    m = json.loads(mpath.read_text())
    m["sessions"][0]["guards_irreversible"] = True
    mpath.write_text(json.dumps(m))
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-land-rail-blocked", out
    assert not tp.pushed(fx, iso) and not _pr_created(edge)


def test_pre_publish_blocks_deleted_test_before_publish(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    fix.main_side(fx, "test_keep.py", "def test_one():\n    assert True\n\ndef test_two():\n    assert True\n")
    fix.git(["fetch", "origin", "main"], iso["tree"])
    fix.git(["merge", "--no-edit", "origin/main"], iso["tree"])
    _plan_commit(iso, "test_keep.py", "def test_one():\n    assert True\n")
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-land-test-guard", out
    assert "deletes or modifies existing test" in out["brief"]
    assert not tp.pushed(fx, iso) and not _pr_created(edge)


def test_pre_publish_blocks_newly_added_skip_before_publish(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    _plan_commit(iso, "test_new.py", "import pytest\n\n@pytest.mark.skip(reason='later')\ndef test_x():\n    assert True\n")
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-land-test-guard", out
    assert "refused:" in out["brief"]
    assert not tp.pushed(fx, iso) and not _pr_created(edge)


def test_pre_publish_blocks_existing_skipif_false_to_true_before_publish(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    fix.main_side(fx, "test_cond.py", "import pytest\n\n@pytest.mark.skipif(False, reason='ok')\ndef test_c():\n    assert True\n")
    fix.git(["fetch", "origin", "main"], iso["tree"])
    fix.git(["merge", "--no-edit", "origin/main"], iso["tree"])
    _plan_commit(iso, "test_cond.py", "import pytest\n\n@pytest.mark.skipif(True, reason='ok')\ndef test_c():\n    assert True\n")
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-land-test-guard", out
    assert "refused:" in out["brief"]
    assert not tp.pushed(fx, iso) and not _pr_created(edge)


# --- 3. Plan active-clock expiry during a passing land review prevents merge ---

def test_clock_expiry_during_passing_land_review_prevents_pr_merge(tmp_path, monkeypatch):
    _, iso, edge = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ap.clock_start(plan_dir, "s01", now=1000.0)
    monkeypatch.setattr(ap, "clock_elapsed", lambda p, sid=None, now=None: {
        "session_active_elapsed_s": 100.0, "plan_active_elapsed_s": 100.0, "paused": False})
    orig_gates = lp._gates

    def _expire_during_gates(*a, **kw):
        res = orig_gates(*a, **kw)
        # Clock expires while the passing review ran -> pre-merge check must block merge
        monkeypatch.setattr(ap, "clock_elapsed", lambda p, sid=None, now=None: {
            "session_active_elapsed_s": 80000.0, "plan_active_elapsed_s": 80000.0, "paused": False})
        return res

    monkeypatch.setattr(lp, "_gates", _expire_during_gates)
    out = land.CLI["land"](plan_dir, _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-clock-expired", out
    assert edge.merged is None


def test_clock_expiry_during_passing_land_review_prevents_local_merge(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path)
    plan_dir = str(iso["plan_dir"])
    before_main = fix.origin_main(fx)
    monkeypatch.setattr(ap, "clock_elapsed", lambda p, sid=None, now=None: {
        "session_active_elapsed_s": 100.0, "plan_active_elapsed_s": 100.0, "paused": False})
    orig_gates = lp._gates

    def _expire_during_gates(*a, **kw):
        res = orig_gates(*a, **kw)
        monkeypatch.setattr(ap, "clock_elapsed", lambda p, sid=None, now=None: {
            "session_active_elapsed_s": 80000.0, "plan_active_elapsed_s": 80000.0, "paused": False})
        return res

    monkeypatch.setattr(lp, "_gates", _expire_during_gates)
    out = land.CLI["land"](plan_dir, _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-clock-expired", out
    assert fix.origin_main(fx) == before_main


# --- 4. Post-CI-settlement strict required-checks inside merge_when_green.py ---

@pytest.mark.parametrize("bad_outcome", ["skipped", "neutral"])
def test_merge_when_green_strict_mode_refuses_skipped_or_neutral_required_context(monkeypatch, bad_outcome):
    checks = [{"name": "verify", "outcome": bad_outcome}, {"name": "lint", "outcome": "success"}]
    s = {"pr": {"state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "headRefOid": "a" * 40, "headRefName": "plan/x", "baseRefName": "main"},
         "checks": checks, "blockers": [], "runs": [], "missing": [], "bad_runs": []}
    refs = mwg.refusals(s, "main", "--squash", "a" * 40, "main", required_contexts=["verify"])
    assert any(f"verify={bad_outcome} (required)" in r for r in refs), refs
    # Without required contexts configured (Gearbox fallback), skipped + >=1 success stays green
    refs_fallback = mwg.refusals(s, "main", "--squash", "a" * 40, "main", required_contexts=[])
    assert refs_fallback == [], refs_fallback


def test_merge_when_green_strict_mode_reapplied_after_land_hold_wait(monkeypatch):
    t = [100.0]
    holds = [{"plan": "other", "reason": "lease", "expires_at": "2099-01-01T00:00:00+00:00"}, None]
    monkeypatch.setattr(mwg, "_now", lambda: t[0])
    monkeypatch.setattr(mwg, "_sleep", lambda dt: t.__setitem__(0, t[0] + dt))
    monkeypatch.setattr(mwg, "land_hold", lambda repo: holds.pop(0) if holds else None)
    monkeypatch.setattr(mwg, "expected_workflows", lambda repo, sha, pr: [])
    s = {"pr": {"state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "headRefOid": "a" * 40, "headRefName": "plan/x", "baseRefName": "main"},
         "checks": [{"name": "ci", "outcome": "skipped"}, {"name": "other", "outcome": "success"}],
         "blockers": [], "runs": [], "missing": [], "bad_runs": []}
    monkeypatch.setattr(mwg, "wait_for_settled", lambda *a, **kw: (s, False))
    monkeypatch.setattr(mwg, "required_status_checks", lambda repo, branch: ["ci"])
    monkeypatch.setattr(mwg, "base_refusals", lambda *a, **kw: [])
    ns = argparse.Namespace(poll=1, settle=30, timeout=60, expect_base="main", expect_base_sha=None,
                            strict_required_checks=True)
    waited, reasons, timed_out = mwg.land_gate("o/r", 1, "a" * 40, "--squash", "main", ns, 500.0)
    assert waited > 0 and not timed_out
    assert any("ci=skipped (required)" in r for r in reasons), reasons


# --- 5. Two-lane dirty-worktree hygiene & 2x transient retry + atomic decision audit ---

def test_two_lane_auto_hygiene_cleans_untracked_scratch_on_pr_and_local(tmp_path, monkeypatch):
    fx_pr, iso_pr, _ = tp.make(tmp_path / "pr", monkeypatch)
    (Path(iso_pr["tree"]) / "scratch.tmp").write_text("stray scratch\n")
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _args(auto=True))
    assert out_pr["action"] == "landed", out_pr

    fx_loc, iso_loc = tl.make(tmp_path / "loc")
    (Path(iso_loc["tree"]) / "scratch.tmp").write_text("stray scratch\n")
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _args(auto=True))
    assert out_loc["action"] == "landed", out_loc


def test_auto_land_retry_records_decision(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    st = {**lst.new_state(ctx), "gates": [{"gate_id": "g1", "outcome": "skipped", "returncode": None}]}
    attempts = {"n": 0}
    slept = []

    def _flaky_transport():
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise lp.Stop("gate-indeterminate", "gate timed out", undecided=["g1"])
        return {"action": "ok"}

    out = al.run_with_transient_retry(plan_dir, ctx, st, True, _flaky_transport,
                                      backoff=(0.1, 0.2), sleep_fn=slept.append)
    assert out == {"action": "ok"} and attempts["n"] == 3 and slept == [0.1, 0.2]
    decisions = sorted((plan_dir / "_decisions").glob("land.auto-*.md"))
    assert len(decisions) == 2
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines() if ln.strip()]
    retry_events = [e for e in events if e.get("event") == "auto_decision" and e.get("kind") == "land_transient_retry"]
    assert len(retry_events) == 2
    assert ap.get_auto_action_counts(plan_dir, "land")["session_auto_actions"] == 2


def test_refuses_to_retry_short_review_and_held_flake(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    st = lst.new_state(ctx)
    calls = {"short": 0, "flake": 0}

    def _short():
        calls["short"] += 1
        raise lp.Stop("gate-indeterminate", "reviewer read 2 of 10 files (timeout)", short_review={"llm-review-medium": [2, 10]})

    with pytest.raises(lp.Stop):
        al.run_with_transient_retry(plan_dir, ctx, st, True, _short, sleep_fn=lambda _: None)
    assert calls["short"] == 1

    def _flake():
        calls["flake"] += 1
        return {"action": "land-parked", "kind": "gate-flaky", "brief": "held flake timeout"}

    out = al.run_with_transient_retry(plan_dir, ctx, st, True, _flake, sleep_fn=lambda _: None)
    assert out["kind"] == "gate-flaky" and calls["flake"] == 1


# --- 6. RL-03: Land-review self-repair (including adversarial-review, round-3 cap, stagnation) ---

def test_review_gate_and_adversarial_repair_directive_and_stagnation(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    st: dict[str, Any] = {**lst.new_state(ctx), "auto": True, "lane": "pr", "reviewed_sha": lst.rev(ctx["plan_tree"], "HEAD"), "gate_key": "k1"}
    view = {"land_path": ctx["plan_tree"], "expected": lst.rev(ctx["root"], ctx["upstream"])}
    gates = {
        "adversarial-review": {"kind": "skill", "skill": "adversarial-review"},
        "llm-review-medium": {"kind": "argv", "argv": ["true"], "env_allowlist": ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]},
    }
    # Red adversarial-review WITHOUT findings artifact is NOT auto-repairable
    rec_no_art = {"gate_id": "adversarial-review", "outcome": "fail", "findings_count": 2, "result_file": None}
    assert lpr.local_gate_repair(str(plan_dir), ctx, st, view, [rec_no_art], gates) is None

    # Red adversarial-review WITH non-empty findings artifact emits land-repair + atomic decision
    monkeypatch.setattr(lpr, "_dry_run", lambda p, add: None)
    art = plan_dir / "adv-findings.md"
    art.write_text("CRITICAL: missing bounds check in parser\n")
    rec_art = {"gate_id": "adversarial-review", "outcome": "fail", "findings_count": 2, "result_file": str(art)}
    d1 = lpr.local_gate_repair(str(plan_dir), ctx, st, view, [rec_art], gates)
    assert d1 is not None and d1["action"] == "land-repair" and d1["round"] == 1
    assert any((plan_dir / "_decisions").glob("land.auto-*.md"))

    # Stagnation breaker: non-shrinking finding counts across rounds halts with repair-stagnated
    st["gate_key"] = "k2"
    st["repair"]["rounds"].append({"round": 2, "candidate": {"code": "k1b"}, "directive": d1})
    st["auto_review_history"] = {"adversarial-review": [{"count": 2, "signature": "s1"}, {"count": 2, "signature": "s2"}]}
    art.write_text("CRITICAL: still 2 findings\n")
    # Mark lr1 DONE in PLAN.html so _round advances instead of replacing
    html = plan_dir / "PLAN.html"
    if html.is_file():
        html.write_text(html.read_text().replace("TODO", "DONE"))
    monkeypatch.setattr(lpr, "_status", lambda p, sid: "DONE")
    parked = lpr.local_gate_repair(str(plan_dir), ctx, st, view, [rec_art], gates)
    assert parked is not None and parked["action"] == "land-parked" and parked["kind"] == "repair-stagnated"


def test_review_repair_round_3_cap(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    st = {**lst.new_state(ctx), "auto": True, "lane": "pr", "reviewed_sha": lst.rev(ctx["plan_tree"], "HEAD"), "gate_key": "k4"}
    st["repair"] = {"rounds": [{"round": i, "candidate": {"code": f"k{i}"}, "directive": {"add_session": {"sid": f"lr{i}"}}} for i in (1, 2, 3)]}
    view = {"land_path": ctx["plan_tree"], "expected": lst.rev(ctx["root"], ctx["upstream"])}
    gates = {"llm-review-medium": {"kind": "argv", "argv": ["true"], "env_allowlist": ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]}}
    rec = {"gate_id": "llm-review-medium", "outcome": "fail", "findings_count": 1, "excerpt": "finding"}
    monkeypatch.setattr(lpr, "_status", lambda p, sid: "DONE")
    parked = lpr.local_gate_repair(str(plan_dir), ctx, st, view, [rec], gates)
    assert parked is not None and parked["action"] == "land-parked" and parked["kind"] == "repair-exhausted"


# --- 7. RL-03: Cause-tagged on_box_hold & reachable auto on-box Claude verifier ---

def test_non_opted_in_cause_no_opt_in_parks_then_opt_in_passing_rerun_clears_only_that_hold(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st: dict[str, Any] = {**lst.new_state(ctx), "auto": True, "lane": "pr"}

    # Step 1: NOT opted in -> stamps on_box_hold + on_box_hold_causes[gid] == CAUSE_NO_OPT_IN
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: False)
    monkeypatch.setattr(al.scr, "approved", lambda ssot, cwd: False)
    lp._hold_on_box(plan_dir, ctx, st, ["llm-review-medium"], {"llm-review-medium": vpk.CAUSE_NO_OPT_IN},
                    auto=True, cwd=ctx["plan_tree"])
    assert st["on_box_hold"] == ["llm-review-medium"]
    assert st["on_box_hold_causes"]["llm-review-medium"] == vpk.CAUSE_NO_OPT_IN
    assert lp._held(plan_dir, st) is not None

    # Step 2: Explicit opt-in verified + passing rerun clears ONLY CAUSE_NO_OPT_IN -> merge unblocked!
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: True)
    assert al.clear_opted_in_on_box_hold(st, "llm-review-medium", cwd=ctx["plan_tree"]) is True
    assert not st.get("on_box_hold")
    assert lp._held(plan_dir, st) is None


def test_fresh_opted_in_cause_no_opt_in_does_not_stamp_hold_and_reruns_candidate(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st = {**lst.new_state(ctx), "auto": True, "lane": "pr", "reviewed_sha": lst.rev(ctx["plan_tree"], "HEAD")}
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: True)
    land_record_called = []
    monkeypatch.setattr(land, "land_record", lambda *a, **kw: land_record_called.append(a))

    # Fresh park with opted-in CAUSE_NO_OPT_IN does NOT stamp sticky on_box_hold
    lp._hold_on_box(plan_dir, ctx, st, ["llm-review-medium"], {"llm-review-medium": vpk.CAUSE_NO_OPT_IN},
                    auto=True, cwd=ctx["plan_tree"])
    assert not st.get("on_box_hold")

    # Reachable recovery reruns gate directly on pinned candidate (never calling land.land_record)
    reran = []
    rec_on_box = {"gate_id": "llm-review-medium", "outcome": lgt.ON_BOX, "cause": vpk.CAUSE_NO_OPT_IN}
    res = al.try_auto_on_box_claude(
        plan_dir, ctx, st, "llm-review-medium", ctx["plan_tree"], rec_on_box,
        lambda: reran.append(1) or {"gate_id": "llm-review-medium", "outcome": "pass", "findings_count": 0},
    )
    assert res["outcome"] == "pass" and reran == [1] and not land_record_called
    assert not st.get("on_box_hold")


def test_cross_family_restricted_hold_stays_strictly_sticky_forever(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st: dict[str, Any] = {**lst.new_state(ctx), "auto": True, "lane": "pr"}
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: True)

    # Restricted repo ('cross_family') ALWAYS stamps sticky hold even when Claude verifier is opted in
    lp._hold_on_box(plan_dir, ctx, st, ["cross-family-review-medium", "llm-review-medium"],
                    {"cross-family-review-medium": "cross_family", "llm-review-medium": vpk.CAUSE_NO_OPT_IN},
                    auto=True, cwd=ctx["plan_tree"])
    assert st["on_box_hold"] == ["cross-family-review-medium"]
    assert st["on_box_hold_causes"]["cross-family-review-medium"] == "cross_family"

    # Even if a rerun returns pass, cross_family hold NEVER clears
    assert al.clear_opted_in_on_box_hold(st, "cross-family-review-medium", cwd=ctx["plan_tree"]) is False
    assert st["on_box_hold"] == ["cross-family-review-medium"]
    assert lp._held(plan_dir, st) is not None

    # Pre-publish check also blocks auto-land while cross_family hold stands
    base = lst.rev(ctx["root"], ctx["upstream"])
    head = lst.rev(ctx["plan_tree"], "HEAD")
    hit = al.pre_publish_check(plan_dir, ctx, st, base, head, ctx["plan_tree"])
    assert hit is not None and hit[0] == "auto-land-on-box-hold"


# --- 8. Rework round 2 regression tests for all 8 findings ---

@pytest.mark.parametrize("name,old_src,new_src", [
    ("pytestmark_skip", "", "import pytest\npytestmark = pytest.mark.skip\ndef test_x(): assert False\n"),
    ("pytestmark_skipif_true", "", "import pytest\npytestmark = [pytest.mark.skipif(True, reason='x')]\ndef test_x(): pass\n"),
    ("skipif_false_to_skip",
     "import pytest\n@pytest.mark.skipif(False, reason='ok')\ndef test_x(): pass\n",
     "import pytest\n@pytest.mark.skip(reason='no')\ndef test_x(): pass\n"),
    ("skipif_kw_condition_true",
     "import pytest\n@pytest.mark.skipif(condition=False, reason='ok')\ndef test_x(): pass\n",
     "import pytest\n@pytest.mark.skipif(condition=True, reason='no')\ndef test_x(): pass\n"),
    ("skip_moved_between_tests",
     "import pytest\n@pytest.mark.skip\ndef test_a(): pass\ndef test_b(): pass\n",
     "import pytest\ndef test_a(): pass\n@pytest.mark.skip\ndef test_b(): pass\n"),
    ("pytest_param_marks_skip",
     "import pytest\n@pytest.mark.parametrize('x', [1])\ndef test_p(x): pass\n",
     "import pytest\n@pytest.mark.parametrize('x', [pytest.param(1, marks=pytest.mark.skip)])\ndef test_p(x): pass\n"),
    ("pytest_importorskip",
     "def test_i(): pass\n",
     "import pytest\ndef test_i(): pytest.importorskip('missing_mod')\n"),
    ("raise_unittest_skiptest",
     "def test_u(): pass\n",
     "import unittest\ndef test_u(): raise unittest.SkipTest('nope')\n"),
    ("from_pytest_import_skip",
     "def test_s(): pass\n",
     "from pytest import skip\ndef test_s(): skip('nope')\n"),
    ("aliased_import_skip",
     "def test_a(): pass\n",
     "from pytest import skip as s\ndef test_a(): s('nope')\n"),
])
def test_test_diff_guard_blocks_all_python_skip_variants(name, old_src, new_src):
    import auto_land_guards as alg
    err = alg._check_py_test_file(old_src, new_src, "test_m.py")
    assert err is not None, f"variant {name} bypassed AST test-diff guard"


def test_test_diff_guard_blocks_pytestmark_and_non_py_end_to_end(tmp_path, monkeypatch):
    import auto_land_guards as alg
    for non_py in ("web/app.test.ts", "src/foo.spec.js", "pkg/x_test.go", "crate/y_test.rs", "src/FooTest.java", "src/APITest.java", "__tests__/B.tsx", "references/ship-tail/test_runner_log_path.sh", "smoke.bats", "test/a_test.dart"):
        assert alg._is_test_file(non_py), non_py
    # Adding a brand-new clean test to an existing Python test file is allowed
    assert alg._check_py_test_file("def test_a(): assert True\n", "def test_a(): assert True\n\ndef test_b(): assert True\n", "test_m.py") is None
    # End-to-end PR lane blocks pytestmark = pytest.mark.skip before publish
    fx, iso, edge = tp.make(tmp_path / "pm", monkeypatch)
    _plan_commit(iso, "test_pm.py", "import pytest\npytestmark = pytest.mark.skip\ndef test_x(): assert False\n")
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-land-test-guard", out
    assert not tp.pushed(fx, iso) and not _pr_created(edge)
    # Non-Python test file skip addition and deletion both blocked before publish
    fx2, iso2, edge2 = tp.make(tmp_path / "js", monkeypatch)
    fix.main_side(fx2, "web/app.test.ts", "it('works', () => expect(1).toBe(1));\n")
    fix.git(["fetch", "origin", "main"], iso2["tree"])
    fix.git(["merge", "--no-edit", "origin/main"], iso2["tree"])
    _plan_commit(iso2, "web/app.test.ts", "it.skip('works', () => expect(1).toBe(1));\n")
    out2 = land.CLI["land"](str(iso2["plan_dir"]), _args(auto=True))
    assert out2["action"] == "land-parked" and out2["kind"] == "auto-land-test-guard", out2
    assert not tp.pushed(fx2, iso2) and not _pr_created(edge2)
    # Non-Python test file deletion blocked
    fx3, iso3, edge3 = tp.make(tmp_path / "go", monkeypatch)
    fix.main_side(fx3, "pkg/x_test.go", "package p\nfunc TestX(t *testing.T) {}\n")
    fix.git(["fetch", "origin", "main"], iso3["tree"])
    fix.git(["merge", "--no-edit", "origin/main"], iso3["tree"])
    (Path(iso3["tree"]) / "pkg" / "x_test.go").unlink()
    fix.git(["rm", "pkg/x_test.go"], iso3["tree"])
    fix.git(["commit", "-m", "delete go test"], iso3["tree"])
    out3 = land.CLI["land"](str(iso3["plan_dir"]), _args(auto=True))
    assert out3["action"] == "land-parked" and out3["kind"] == "auto-land-test-guard", out3
    assert "deletes existing test file" in out3["brief"]
    assert not tp.pushed(fx3, iso3) and not _pr_created(edge3)


def test_run_py_parsers_accept_no_auto_land_on_land_and_land_resume(tmp_path):
    import run_parsers as rp
    parser = argparse.ArgumentParser(prog="run.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    rp._add_land_parsers(sub)
    a1 = parser.parse_args(["land", str(tmp_path), "--auto", "--no-auto-land"])
    a2 = parser.parse_args(["land-resume", str(tmp_path), "--no-auto-land"])
    a3 = parser.parse_args(["land", str(tmp_path), "--no-auto"])
    a4 = parser.parse_args(["land-resume", str(tmp_path), "--no-auto"])
    assert a1.no_auto_land is True and a1.auto is True and a1.no_auto is False
    assert a2.no_auto_land is True and a2.auto is None and a2.no_auto is False
    assert a3.no_auto is True and a3.auto is None and a3.no_auto_land is False
    assert a4.no_auto is True and a4.auto is None and a4.no_auto_land is False


def test_cli_flag_parity_standalone_land_and_land_route_honor_no_auto(tmp_path, monkeypatch):
    seen: dict[str, argparse.Namespace] = {}
    monkeypatch.setitem(land.CLI, "land", lambda p, a: seen.setdefault("land", a))
    monkeypatch.setitem(land.CLI, "land-resume", lambda p, a: seen.setdefault("resume", a))
    land._cli(["land", str(tmp_path), "--auto", "--no-auto"])
    land._cli(["land-resume", str(tmp_path), "--no-auto", "--no-auto-land"])
    assert seen["land"].auto is True and seen["land"].no_auto is True and seen["land"].no_auto_land is False
    assert seen["resume"].auto is None and seen["resume"].no_auto is True and seen["resume"].no_auto_land is True
    assert al.is_auto_active(tmp_path, {"auto": True}, seen["land"]) is False
    assert al.should_use_two_lane(tmp_path, seen["land"], {}) is True
    assert al.should_use_two_lane(tmp_path, SimpleNamespace(legacy_land=True), {}) is False


def test_pr_lane_ignores_stale_gates_from_previous_candidate(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st = {**lst.new_state(ctx), "lane": "pr", "auto": True,
          "gates": [{"gate_id": "adversarial-review", "outcome": "fail"}]}
    lst.save(plan_dir, ctx, st)
    out = land.CLI["land"](plan_dir, _args(auto=True))
    assert out["action"] == "landed", out


def test_merge_when_green_deadline_epoch_refuses_merge_and_land_pr_passes_it(tmp_path, monkeypatch):
    # 1. merge_when_green._merge refuses right before gh pr merge when deadline_epoch expired
    gh_called = []
    with monkeypatch.context() as mp:
        mp.setattr(mwg, "_now", lambda: 2000.0)
        mp.setattr(mwg, "log", lambda *a, **kw: None)
        mp.setattr(mwg, "base_refusals", lambda *a, **kw: [])
        mp.setattr(mwg.subprocess, "run", lambda *a, **kw: gh_called.append(a))
        ns = argparse.Namespace(pr=1, expect_base_sha=None, deadline_epoch=1999.0, argv=None, races=0)
        rc = mwg._merge(ns, "o/r", "https://github.com/o/r/pull/1", "a" * 40, {"pr": {}}, "--squash", "main", 0)
        assert rc == 1 and not gh_called

    # 2. land_pr._merge passes --deadline-epoch and parks auto-clock-expired if helper reports deadline expired
    _, iso, edge = tp.make(tmp_path, monkeypatch)
    seen_argv: list[list[str]] = []
    orig_run = lp._run

    def _capture_and_expire(argv, cwd, timeout=lp.NET_TIMEOUT_S):
        if len(argv) >= 2 and str(lp.MERGE_HELPER) in str(argv[1]):
            seen_argv.append(list(argv))
            return 1, "merge-when-green: NO MERGE https://github.com/o/r/pull/1: deadline expired\n", ""
        return orig_run(argv, cwd, timeout)

    monkeypatch.setattr(lp, "_run", _capture_and_expire)
    out = land.CLI["land"](str(iso["plan_dir"]), _args(auto=True))
    assert out["action"] == "land-parked" and out["kind"] == "auto-clock-expired", out
    assert seen_argv and "--deadline-epoch" in seen_argv[0]
    assert edge.merged is None


def test_transient_503_on_pr_push_and_local_push_retries_with_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(al.time, "sleep", lambda _: None)
    # PR lane: git push fails twice with HTTP 503 then succeeds
    _, iso_pr, _ = tp.make(tmp_path / "pr", monkeypatch)
    orig_git_pr = lp.git
    push_calls = {"n": 0}

    def _flaky_pr_git(argv, cwd, **kw):
        if argv and argv[0] == "push":
            push_calls["n"] += 1
            if push_calls["n"] <= 2:
                return 1, "", "fatal: unable to access: The requested URL returned error: HTTP 503 Service Unavailable"
        return orig_git_pr(argv, cwd, **kw)

    monkeypatch.setattr(lp, "git", _flaky_pr_git)
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _args(auto=True))
    assert out_pr["action"] == "landed" and push_calls["n"] == 3, (out_pr, push_calls)
    assert len(list((iso_pr["plan_dir"] / "_decisions").glob("land.auto-*.md"))) == 2

    # Local lane: git push fails once with HTTP 503 then succeeds
    import land_local as lloc
    _, iso_loc = tl.make(tmp_path / "loc")
    orig_git_loc = lloc.git
    loc_push = {"n": 0}

    def _flaky_loc_git(argv, cwd, **kw):
        if argv and argv[0] == "push":
            loc_push["n"] += 1
            if loc_push["n"] == 1:
                return 1, "", "HTTP 503 Service Unavailable"
        return orig_git_loc(argv, cwd, **kw)

    monkeypatch.setattr(lloc, "git", _flaky_loc_git)
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _args(auto=True))
    assert out_loc["action"] == "landed" and loc_push["n"] == 2, (out_loc, loc_push)


def test_no_auto_land_persists_opt_out_over_run_state_auto_mode(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ap.set_auto_mode(plan_dir, True)
    scratch = Path(iso["tree"]) / "scratch.tmp"
    scratch.write_text("keep me\n")
    out = land.CLI["land"](plan_dir, _args(no_auto_land=True))
    assert out["action"] == "land-parked" and scratch.exists(), (out, scratch.exists())
    # --no-auto-land opts out of auto-merge while preserving auto_mode for bounded land-repair.
    assert ap.get_auto_mode(plan_dir) is True
    assert al.is_auto_repair_authorized(plan_dir) is True
    # Subsequent resume without --no-auto-land stays non-auto-land (two-lane default still stops at pr-ready)
    assert al.is_auto_active(plan_dir, lst.load(plan_dir, lst.context(plan_dir))) is False
    assert al.should_use_two_lane(plan_dir, _args(), lst.load(plan_dir, lst.context(plan_dir))) is True


def test_legacy_unknown_cause_on_box_hold_never_downgrades_to_clearable(monkeypatch):
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: True)
    st: dict[str, Any] = {"on_box_hold": ["llm-review-medium"]}
    al.record_on_box_hold(st, ["llm-review-medium"], {"llm-review-medium": vpk.CAUSE_NO_OPT_IN}, auto=False)
    assert st["on_box_hold_causes"]["llm-review-medium"] == "unknown"
    assert al.clear_opted_in_on_box_hold(st, "llm-review-medium") is False
    assert st["on_box_hold"] == ["llm-review-medium"]


def test_gate_indeterminate_does_not_retry_on_excerpt_prose_keywords():
    brief = "... could not decide ... no verdict array; the test asserts a connection refused path and 503 timeout"
    assert al.is_transient_failure("gate-indeterminate", {"short_review": None}, brief, {"gates": []}) is False
    assert al.is_transient_failure(
        "gate-indeterminate", {"short_review": None}, brief,
        {"gates": [{"gate_id": "llm-review-medium", "outcome": "skipped", "returncode": 2}]},
    ) is False
    assert al.is_transient_failure(
        "gate-indeterminate", {"short_review": None}, "gate exited",
        {"gates": [{"gate_id": "llm-review-medium", "outcome": "skipped", "returncode": None}]},
    ) is True


# --- 9. --two-lane --no-auto-land routing (test-diff guard matrix lives in test_auto_land_test_guard.py) ---

def test_two_lane_with_no_auto_land_on_fresh_plan_routes_to_two_lane_pr_ready(tmp_path, monkeypatch):
    _, iso, edge = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    calls = _legacy_spy(monkeypatch)
    out = land.CLI["land"](plan_dir, _args(two_lane=True, no_auto_land=True))
    assert out["action"] == "pr-ready", out
    assert not calls, "legacy land must not be called for --two-lane --no-auto-land"
    saved = tp.state(iso["state"])
    assert saved["lane"] == "pr" and saved["auto"] is False
    assert edge.merged is None
    assert ap.get_auto_mode(plan_dir) is False


# --- 10. Cross-session (s06 <-> s07) wiring regressions ---

def _parse_run_land(argv: list[str]) -> argparse.Namespace:
    import run_parsers as rp
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    rp._add_land_parsers(sub)
    return p.parse_args(argv)


def test_sync_plan_auto_mode_no_auto_land_persists_and_blocks_plain_land_automerge(tmp_path, monkeypatch):
    import auto_rework as arw
    ns_no_land = argparse.Namespace(
        auto=True, no_auto=False, no_auto_land=True,
        auto_max_rework=None, auto_session_budget_min=None, auto_plan_budget_min=None,
    )
    _, iso, edge = tp.make(tmp_path / "plain", monkeypatch)
    plan_dir = str(iso["plan_dir"])
    arw.sync_plan_auto_mode(plan_dir, ns_no_land)
    # Session rework stays in auto mode, while auto-land opt-out is persisted.
    assert ap.get_auto_mode(plan_dir) is True
    assert arw.get_auto_overrides(plan_dir).get("no_auto_land") is True
    plain = _parse_run_land(["land", plan_dir])
    assert al.is_auto_active(plan_dir, None, plain) is False
    assert al.should_use_two_lane(plan_dir, plain, None) is True
    out = land.CLI["land"](plan_dir, plain)
    assert out["action"] == "pr-ready", out
    assert edge.merged is None

    # Even with explicit --two-lane (without --auto) on a fresh plan, persisted no_auto_land prevents auto-merge.
    _, iso2, edge2 = tp.make(tmp_path / "twolane", monkeypatch)
    plan2 = str(iso2["plan_dir"])
    arw.sync_plan_auto_mode(plan2, ns_no_land)
    out_tl = land.CLI["land"](plan2, _parse_run_land(["land", plan2, "--two-lane"]))
    assert out_tl["action"] == "pr-ready", out_tl
    assert edge2.merged is None


def test_answer_paths_honor_persisted_no_auto_land_over_saved_st_auto(tmp_path, monkeypatch):
    import auto_rework as arw
    import land_answer as la
    import land_route as lrt

    ns_no_land = argparse.Namespace(
        auto=False, no_auto=False, no_auto_land=True,
        auto_max_rework=None, auto_session_budget_min=None, auto_plan_budget_min=None,
    )
    for label, call_fn in (
        ("land_route.answer", lambda p, rec: lrt.answer(p, rec, land.land)),
        ("land_answer.then_land", lambda p, rec: la.then_land(p, rec, land.land)),
    ):
        _, iso, edge = tp.make(tmp_path / label.replace(".", "_"), monkeypatch)
        plan_dir = str(iso["plan_dir"])
        ctx = lst.context(plan_dir)
        assert ctx is not None
        st = {**lst.new_state(ctx), "lane": "pr", "auto": True}
        lst.save(plan_dir, ctx, st)
        arw.sync_plan_auto_mode(plan_dir, ns_no_land)
        assert al.is_auto_active(plan_dir, st) is False
        out = call_fn(plan_dir, {"action": "land-gate-recorded", "gate": "review", "outcome": "pass"})
        assert out["action"] == "pr-ready", (label, out)
        assert edge.merged is None, (label, edge.merged)


def test_explicit_land_auto_clears_persisted_no_auto_land_for_downstream_checks(tmp_path, monkeypatch):
    import auto_rework as arw

    _, iso, edge = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ns_no_land = argparse.Namespace(
        auto=True, no_auto=False, no_auto_land=True,
        auto_max_rework=None, auto_session_budget_min=None, auto_plan_budget_min=None,
    )
    arw.sync_plan_auto_mode(plan_dir, ns_no_land)
    assert arw.get_auto_overrides(plan_dir).get("no_auto_land") is True

    out = land.CLI["land"](plan_dir, _parse_run_land(["land", plan_dir, "--auto"]))
    assert out["action"] == "landed" and edge.merged is not None, out
    assert "no_auto_land" not in arw.get_auto_overrides(plan_dir)
    saved = lst.load(plan_dir, lst.context(plan_dir))
    assert saved is not None
    assert al.is_auto_active(plan_dir, saved) is True
    gates = {"llm-review-medium": {"kind": "argv", "argv": ["true"]}}
    assert al.is_auto_repairable_gate(plan_dir, saved, gates, {"gate_id": "llm-review-medium", "outcome": "fail"}) is True


def test_try_auto_on_box_claude_holds_lock_when_saving_passing_rerun(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st: dict[str, Any] = {
        **lst.new_state(ctx), "auto": True, "lane": "pr",
        "on_box_hold": ["llm-review-medium"],
        "on_box_hold_causes": {"llm-review-medium": vpk.CAUSE_NO_OPT_IN},
    }
    monkeypatch.setattr(vpk, "claude_verifier_opted_in", lambda path=None: True)

    lock_state = {"held": False, "enters": 0}

    class _TrackingLock:
        def __enter__(self):
            lock_state["held"] = True
            lock_state["enters"] += 1
            return self

        def __exit__(self, *exc):
            lock_state["held"] = False

    save_held: list[bool] = []
    orig_save = lst.save

    def _checked_save(p, c, s):
        save_held.append(bool(lock_state["held"]))
        return orig_save(p, c, s)

    monkeypatch.setattr(lst, "save", _checked_save)
    rec = {"gate_id": "llm-review-medium", "outcome": lgt.ON_BOX, "cause": vpk.CAUSE_NO_OPT_IN}
    res = al.try_auto_on_box_claude(
        plan_dir, ctx, st, "llm-review-medium", ctx["plan_tree"], rec,
        lambda: {"gate_id": "llm-review-medium", "outcome": "pass", "findings_count": 0},
        lock=_TrackingLock(),
    )
    assert res["outcome"] == "pass"
    assert save_held == [True] and lock_state == {"held": False, "enters": 1}
    assert not st.get("on_box_hold")
