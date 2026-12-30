"""Tests for PE-02B: implicit default-ON publish gating, bound land-ack lane routing, and post-publish logging."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import auto_land as al  # noqa: E402
import auto_policy_state as aps  # noqa: E402
import land  # noqa: E402
import land_local  # noqa: E402
import land_pr  # noqa: E402
import land_route as lrt  # noqa: E402
import land_state as lst  # noqa: E402
import publish_auth as pa  # noqa: E402
import run_parsers as rp  # noqa: E402
import test_land_local as tl  # noqa: E402
import test_land_pr as tp  # noqa: E402


@pytest.fixture(autouse=True)
def _enable_two_lane_and_default_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(lrt.ENV, raising=False)
    monkeypatch.delenv(aps.AUTO_DEFAULT_ENV, raising=False)


def _land_args(**kw: Any) -> SimpleNamespace:
    base = {
        "auto": None, "no_auto": False, "no_auto_land": False,
        "two_lane": False, "legacy_land": False, "cost_report": None,
        "auto_max_rework": None, "auto_session_budget_min": None, "auto_plan_budget_min": None,
    }
    return SimpleNamespace(**{**base, **kw})


def _events(plan_dir: Path, name: str) -> list[dict[str, Any]]:
    ndjson = plan_dir / "run.ndjson"
    if not ndjson.is_file():
        return []
    rows = [json.loads(ln) for ln in ndjson.read_text(encoding="utf-8").split("\n") if ln.strip()]
    return [r for r in rows if r.get("event") == name]


def _pr_created(edge: Any) -> bool:
    return any(len(c) >= 3 and c[1] == "pr" and c[2] == "create" for c in edge.gh_calls)


def _set_post_session_git(plan_dir: Path, git_mode: str) -> None:
    mpath = plan_dir / "manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    manifest["sessions"][0]["post_session"] = {"git": git_mode}
    mpath.write_text(json.dumps(manifest), encoding="utf-8")


# --- (a) land parser tri-state flags ---

@pytest.mark.parametrize("cmd", ["land", "land-resume"])
def test_land_parsers_tri_state_auto_flags(tmp_path: Path, cmd: str) -> None:
    p_run = argparse.ArgumentParser(prog="run.py")
    rp._add_land_parsers(p_run.add_subparsers(dest="cmd", required=True))
    p_standalone = argparse.ArgumentParser(prog="land.py")
    sub = p_standalone.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser(cmd)
    sp.add_argument("plan_dir")
    al.add_land_flags(sp, env_name=lrt.ENV)

    for parser in (p_run, p_standalone):
        plain = parser.parse_args([cmd, str(tmp_path)])
        assert plain.auto is None and plain.no_auto is False and plain.no_auto_land is False
        explicit = parser.parse_args([cmd, str(tmp_path), "--auto"])
        assert explicit.auto is True and explicit.no_auto is False
        no_auto = parser.parse_args([cmd, str(tmp_path), "--no-auto"])
        assert no_auto.auto is None and no_auto.no_auto is True
        interactive = parser.parse_args([cmd, str(tmp_path), "--interactive"])
        assert interactive.auto is None and interactive.no_auto is True


# --- (b) implicit default-ON commit-only refusal (0 push, 0 PR, 0 merge, 0 local publish) ---

def test_default_auto_does_not_authorize_undeclared_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # PR lane: 0 git push, 0 gh pr create, 0 PR merge, 0 land_published
    fx_pr, iso_pr, edge_pr = tp.make(tmp_path / "pr", monkeypatch)
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _land_args())
    assert out_pr["action"] == "land-awaits-review", out_pr
    assert out_pr["reason"] == "publish_not_authorized"
    assert out_pr["lane"] == "pr"
    assert out_pr["candidate"]["gate_digest"] == pa.PR_PRE_PUBLISH_DIGEST
    assert out_pr["candidate"]["merge_sha"] is None
    assert not tp.pushed(fx_pr, iso_pr), "implicit default-ON must not push branch"
    assert not _pr_created(edge_pr), "implicit default-ON must not open PR"
    assert edge_pr.merged is None and not edge_pr.helper, "implicit default-ON must not merge PR"
    assert _events(iso_pr["plan_dir"], "land_published") == []
    st_pr = tp.state(iso_pr["state"])
    assert st_pr["state"] == "awaiting_review" and st_pr["lane"] == "pr"
    assert "run.py land-ack" in (iso_pr["plan_dir"] / lst.NOTICE_FILE).read_text(encoding="utf-8")

    # Local lane: 0 local publish, 0 remote push, 0 land_published
    fx_loc, iso_loc = tl.make(tmp_path / "local")
    before_origin = fix.origin_main(fx_loc)
    before_local = fix.local_main(fx_loc)
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _land_args())
    assert out_loc["action"] == "land-awaits-review", out_loc
    assert out_loc["reason"] == "publish_not_authorized"
    assert out_loc["lane"] == "local"
    assert out_loc["merged_sha"] == out_loc["candidate"]["merge_sha"]
    assert out_loc["command"]
    assert fix.origin_main(fx_loc) == before_origin and fix.local_main(fx_loc) == before_local
    assert tl.ref(fx_loc, "refs/plan-ready/plan-a") == out_loc["merged_sha"]
    assert _events(iso_loc["plan_dir"], "land_published") == []
    st_loc = tp.state(iso_loc["state"])
    assert st_loc["state"] == "awaiting_review" and st_loc["lane"] == "local"


# --- (c) real land.CLI['land-ack'] round-trip + stale rejection (incl. PR edit+revert) ---

def test_land_ack_pr_lane_round_trip_and_edit_revert_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    parked = land.CLI["land"](str(plan_dir), _land_args())
    assert parked["action"] == "land-awaits-review" and parked["lane"] == "pr"
    assert not tp.pushed(fx, iso) and not _pr_created(edge)

    # Intervening code edit followed by revert: tree is identical, but intervening commit touched src/feature.py.
    fix.work(iso["tree"], "src/feature.py", "F = 2\n", "temp edit")
    fix.work(iso["tree"], "src/feature.py", "F = 1\n", "revert edit")

    stale = land.CLI["land-ack"](str(plan_dir), SimpleNamespace(note="approve stale"))
    assert stale["action"] == "land-awaits-review" and stale["outcome"] == "awaits-review", stale
    assert not tp.pushed(fx, iso) and not _pr_created(edge)
    assert _events(plan_dir, "land_published") == []
    st_mid = tp.state(iso["state"])
    assert st_mid["state"] == "awaiting_review" and st_mid.get("invalidated_from")

    # Fresh land-ack on the new candidate succeeds and opens PR (stops at pr-ready without auto-merge).
    fresh = land.CLI["land-ack"](str(plan_dir), SimpleNamespace(note="approve fresh"))
    assert fresh["action"] == "pr-ready" and fresh["outcome"] == "pr-ready", fresh
    assert tp.pushed(fx, iso) and _pr_created(edge) and edge.merged is None
    st_done = tp.state(iso["state"])
    assert st_done["publish_authorized_by"] == "land_ack"
    pubs = _events(plan_dir, "land_published")
    assert len(pubs) == 1 and pubs[0]["lane"] == "pr" and pubs[0]["publish_authorized_by"] == "land_ack"


def test_land_ack_local_lane_round_trip_and_stale_rejection(tmp_path: Path) -> None:
    fx, iso = tl.make(tmp_path)
    plan_dir = iso["plan_dir"]
    before = fix.origin_main(fx)

    parked = land.CLI["land"](str(plan_dir), _land_args())
    assert parked["action"] == "land-awaits-review" and parked["lane"] == "local"
    assert fix.origin_main(fx) == before

    # Mutate plan_head so the parked candidate becomes stale.
    fix.work(iso["tree"], "src/feature.py", "F = 2\n", "change after park")
    stale = land.CLI["land-ack"](str(plan_dir), SimpleNamespace(note="stale ack"))
    assert stale["action"] == "land-awaits-review" and stale["outcome"] == "awaits-review", stale
    assert fix.origin_main(fx) == before
    assert _events(plan_dir, "land_published") == []
    st_mid = tp.state(iso["state"])
    assert st_mid["state"] == "awaiting_review" and st_mid.get("invalidated_from")

    # Fresh ack reuses the new READY_REF merge commit and publishes cleanly.
    fresh = land.CLI["land-ack"](str(plan_dir), SimpleNamespace(note="fresh ack"))
    assert fresh["action"] == "landed" and fresh["outcome"] == "pushed", fresh
    assert fix.origin_main(fx) == fresh["merge_sha"] == stale["merged_sha"]
    st_done = tp.state(iso["state"])
    assert st_done["publish_authorized_by"] == "land_ack"
    pubs = _events(plan_dir, "land_published")
    assert len(pubs) == 1 and pubs[0]["lane"] == "local" and pubs[0]["publish_authorized_by"] == "land_ack"


# --- (d) fresh land --auto without creating land.json, legacy zero-write, and --no-auto-land ---

def test_fresh_land_explicit_auto_routes_both_lanes_preserves_default_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_calls: list[Any] = []
    monkeypatch.setattr(land, "land", lambda p, **kw: legacy_calls.append((p, kw)) or {"action": "legacy"})

    # PR lane fresh plan (no land.json, persisted default auto_mode_source)
    fx_pr, iso_pr, edge_pr = tp.make(tmp_path / "pr", monkeypatch)
    aps.sync_auto_mode(iso_pr["plan_dir"], _land_args())
    assert not iso_pr["state"].exists()
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _land_args(auto=True))
    assert out_pr["action"] == "landed" and edge_pr.merged is not None
    assert not legacy_calls
    rs_pr = json.loads((iso_pr["plan_dir"] / "run_state.json").read_text(encoding="utf-8"))
    assert rs_pr["auto_mode_source"] == "default" and rs_pr["explicit_auto_land"] is True
    assert tp.state(iso_pr["state"])["publish_authorized_by"] == "explicit_auto"
    pubs_pr = _events(iso_pr["plan_dir"], "land_published")
    assert len(pubs_pr) == 1 and pubs_pr[0]["publish_authorized_by"] == "explicit_auto"

    # Local lane fresh plan (no land.json, persisted default auto_mode_source)
    fx_loc, iso_loc = tl.make(tmp_path / "local")
    aps.sync_auto_mode(iso_loc["plan_dir"], _land_args())
    assert not iso_loc["state"].exists()
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _land_args(auto=True))
    assert out_loc["action"] == "landed" and fix.origin_main(fx_loc) == out_loc["merge_sha"]
    assert not legacy_calls
    rs_loc = json.loads((iso_loc["plan_dir"] / "run_state.json").read_text(encoding="utf-8"))
    assert rs_loc["auto_mode_source"] == "default" and rs_loc["explicit_auto_land"] is True
    assert tp.state(iso_loc["state"])["publish_authorized_by"] == "explicit_auto"
    pubs_loc = _events(iso_loc["plan_dir"], "land_published")
    assert len(pubs_loc) == 1 and pubs_loc[0]["publish_authorized_by"] == "explicit_auto"


def test_legacy_land_json_without_lane_gets_zero_sync_writes_and_no_auto_land_clears_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, iso, edge = tp.make(tmp_path / "legacy", monkeypatch)
    iso["state"].parent.mkdir(parents=True, exist_ok=True)
    original = '{"state": "awaiting_review"}\n'
    iso["state"].write_text(original, encoding="utf-8")
    save_calls: list[Any] = []
    real_save = lst.save
    monkeypatch.setattr(lst, "save", lambda *a, **kw: save_calls.append(a) or real_save(*a, **kw))
    legacy_calls: list[Any] = []
    monkeypatch.setattr(land, "land", lambda p, **kw: legacy_calls.append(kw) or {"action": "land-awaits-review"})

    out = land.CLI["land-resume"](str(iso["plan_dir"]), _land_args(auto=True))
    assert out["action"] == "land-awaits-review" and len(legacy_calls) == 1
    assert not save_calls and iso["state"].read_text(encoding="utf-8") == original
    assert not edge.gh_calls

    # --no-auto-land clears explicit_auto_land in both run_state.json and two-lane land.json
    _, iso2, _ = tp.make(tmp_path / "optout", monkeypatch)
    plan2 = iso2["plan_dir"]
    ctx2 = lst.context(str(plan2))
    assert ctx2 is not None
    lst.save(str(plan2), ctx2, {**lst.new_state(ctx2), "lane": "pr", "auto": True, "explicit_auto_land": True})
    assert al.sync_land_auto_mode(plan2, ctx2, None, _land_args(auto=True)) is True
    assert pa.is_explicit_publish_auto(plan2) is True
    assert al.sync_land_auto_mode(plan2, ctx2, None, _land_args(no_auto_land=True)) is False
    rs2 = json.loads((plan2 / "run_state.json").read_text(encoding="utf-8"))
    st2 = tp.state(iso2["state"])
    assert rs2["explicit_auto_land"] is False and st2["explicit_auto_land"] is False
    assert pa.is_explicit_publish_auto(plan2, st2) is False
    assert al.is_auto_active(plan2, st2) is False


# --- (e) clock timeout & push/PR/publish failures emit 0 land_published events ---

def test_clock_timeout_and_publish_failures_emit_zero_land_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Local lane clock timeout before publish
    fx_clk, iso_clk = tl.make(tmp_path / "clock")
    before_clk = fix.origin_main(fx_clk)
    now_s = time.time()
    (iso_clk["plan_dir"] / "_auto_clock.json").write_text(
        json.dumps({"schema_version": 1, "paused": False, "sessions": {"s01": {"intervals": [[now_s - 80000, now_s]]}}}),
        encoding="utf-8",
    )
    out_clk = land.CLI["land"](str(iso_clk["plan_dir"]), _land_args(auto=True))
    assert out_clk["action"] == "land-parked" and out_clk["kind"] == "auto-clock-expired", out_clk
    assert fix.origin_main(fx_clk) == before_clk
    assert _events(iso_clk["plan_dir"], "land_published") == []

    # 2. Local lane _publish failure
    _, iso_lf = tl.make(tmp_path / "loc_fail")
    with monkeypatch.context() as patch:
        patch.setattr(land_local, "_publish", lambda *a, **kw: (_ for _ in ()).throw(land_pr.Stop("push-failed", "boom")))
        out_lf = land.CLI["land"](str(iso_lf["plan_dir"]), _land_args(auto=True))
    assert out_lf["action"] == "land-parked" and out_lf["kind"] == "push-failed"
    assert _events(iso_lf["plan_dir"], "land_published") == []

    # 3. PR lane git push failure
    _, iso_pf, _ = tp.make(tmp_path / "pr_push_fail", monkeypatch)
    real_git = land_pr.git
    with monkeypatch.context() as patch:
        patch.setattr(
            land_pr, "git",
            lambda argv, *a, **kw: (1, "", "denied") if argv and argv[0] == "push" else real_git(argv, *a, **kw),
        )
        out_pf = land.CLI["land"](str(iso_pf["plan_dir"]), _land_args(auto=True))
    assert out_pf["action"] == "land-parked" and out_pf["kind"] == "push-failed"
    assert _events(iso_pf["plan_dir"], "land_published") == []

    # 4. PR lane _open_pr failure after push
    _, iso_of, _ = tp.make(tmp_path / "pr_open_fail", monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(land_pr, "_open_pr", lambda *a, **kw: (_ for _ in ()).throw(land_pr.Stop("pr-create-failed", "err")))
        out_of = land.CLI["land"](str(iso_of["plan_dir"]), _land_args(auto=True))
    assert out_of["action"] == "land-parked" and out_of["kind"] == "pr-create-failed"
    assert _events(iso_of["plan_dir"], "land_published") == []


# --- (f) land_local._resume crash recovery preserves pre-stamped publish_authorized_by ---

def test_local_resume_crash_recovery_preserves_publish_authorized_by_and_dedupes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx, iso = tl.make(tmp_path)
    plan_dir = iso["plan_dir"]

    def crash_after_publish(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("simulated crash before _landed")

    with monkeypatch.context() as patch:
        patch.setattr(land_local, "_landed", crash_after_publish)
        with pytest.raises(RuntimeError, match="simulated crash"):
            land.CLI["land"](str(plan_dir), _land_args(auto=True))

    st_crashed = tp.state(iso["state"])
    assert st_crashed["publish_authorized_by"] == "explicit_auto"
    assert fix.origin_main(fx) == st_crashed["publishing"]
    assert _events(plan_dir, "land_published") == []

    # Resume without --auto recovers the published commit and preserves 'explicit_auto' provenance.
    resumed = land_local.land_local(str(plan_dir), auto=False)
    assert resumed["action"] == "landed" and resumed["merge_sha"] == st_crashed["publishing"]
    assert tp.state(iso["state"])["publish_authorized_by"] == "explicit_auto"
    pubs = _events(plan_dir, "land_published")
    assert len(pubs) == 1 and pubs[0]["lane"] == "local" and pubs[0]["publish_authorized_by"] == "explicit_auto"

    # A second resume does not duplicate land_published.
    again = land_local.land_local(str(plan_dir), auto=False)
    assert again["action"] == "landed"
    assert len(_events(plan_dir, "land_published")) == 1


# --- (g) manifest_declared positive persistence in land.json and run.ndjson ---

def test_manifest_declared_shipping_authorizes_publish_without_explicit_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PR lane with post_session.git == 'commit-push-pr'
    fx_pr, iso_pr, edge_pr = tp.make(tmp_path / "pr", monkeypatch)
    _set_post_session_git(iso_pr["plan_dir"], "commit-push-pr")
    out_pr = land.CLI["land"](str(iso_pr["plan_dir"]), _land_args())
    assert out_pr["action"] == "landed" and edge_pr.merged is not None
    assert tp.state(iso_pr["state"])["publish_authorized_by"] == "manifest_declared"
    pubs_pr = _events(iso_pr["plan_dir"], "land_published")
    assert len(pubs_pr) == 1 and pubs_pr[0]["publish_authorized_by"] == "manifest_declared"

    # Local lane with post_session.git == 'commit-push'
    fx_loc, iso_loc = tl.make(tmp_path / "local")
    _set_post_session_git(iso_loc["plan_dir"], "commit-push")
    out_loc = land.CLI["land"](str(iso_loc["plan_dir"]), _land_args())
    assert out_loc["action"] == "landed" and fix.origin_main(fx_loc) == out_loc["merge_sha"]
    assert tp.state(iso_loc["state"])["publish_authorized_by"] == "manifest_declared"
    pubs_loc = _events(iso_loc["plan_dir"], "land_published")
    assert len(pubs_loc) == 1 and pubs_loc[0]["publish_authorized_by"] == "manifest_declared"


def test_a_merge_that_land_ack_refuses_says_so_before_the_owner_answers(tmp_path: Path) -> None:
    fx, iso = tl.make(tmp_path)
    fix.work(iso["tree"], "tests/test_new.py", "import pytest\n\n\n@pytest.mark.skip\ndef test_x():\n    assert True\n", "skip")
    parked = land.CLI["land"](str(iso["plan_dir"]), _land_args())
    assert parked["action"] == "land-awaits-review"
    assert "refuses this merge (auto-land-test-guard" in parked["brief"] and "tests/test_new.py" in parked["brief"]
    assert "land-ack" not in parked["next"] and parked["next"] == parked["command"]
