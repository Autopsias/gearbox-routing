"""Tests for touches normalizer, conflict graph, dependency resolution, and wave scheduler."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.plan_board import collect as cb
from scripts.plan_board.collect import collect_board
from scripts.plan_board.model import (
    BoardSnapshot,
    LifecycleState,
    PlanRecord,
    RepoInfo,
    to_deterministic_json,
)
from scripts.plan_board.touches import (
    NormalizedTouch,
    TouchKind,
    parse_touches,
    touches_overlap,
)
from scripts.plan_board.waves import compute_schedule, plan_key, schedule_board


def _plan(
    slug: str,
    *,
    root: str = "/repos/alpha",
    repo_id: str = "alpha",
    state: LifecycleState = LifecycleState.READY,
    priority: str = "P2",
    created: str = "2026-11-30",
    total_sessions: int = 2,
    touches: list[Any] | None = None,
    target_repos: list[str] | None = None,
    depends_on_plans: list[str] | None = None,
    relations_unreadable: bool = False,
) -> PlanRecord:
    return PlanRecord(
        slug=slug,
        plan_dir=f"{root}/_plans/{slug}",
        canonical_primary_repo_root=root,
        repo_id=repo_id,
        lifecycle_state=state,
        priority=priority,
        created=created,
        total_sessions=total_sessions,
        touches=list(touches) if touches is not None else [],
        target_repos=target_repos,
        depends_on_plans=depends_on_plans,
        relations_unreadable=relations_unreadable,
    )


def _snap(
    plans: list[PlanRecord],
    repos: list[RepoInfo] | None = None,
    *,
    scheduling_unsafe: bool = False,
    diagnostics: list[str] | None = None,
) -> BoardSnapshot:
    if repos is None:
        seen = {p.canonical_primary_repo_root: p.repo_id for p in plans}
        repos = [RepoInfo(root, rid) for root, rid in sorted(seen.items())]
    return BoardSnapshot(
        generated_at="2026-11-30T12:00:00Z",
        repos=repos,
        plans=plans,
        diagnostics=list(diagnostics or ()),
        scheduling_unsafe=scheduling_unsafe,
    )


def _wave_map(waves: list[Any]) -> dict[str, int]:
    return {k: w.wave_number for w in waves for k in w.plan_keys}


def test_touches_all_three_formats_and_classification() -> None:
    raw = [
        ["./src/a.py", "docs/api/"],
        "foo.py (new), ./bar.py [edit]\nbaz/*.py (glob)",
        "[]",
        "none",
        "",
        [],
    ]
    parsed = parse_touches(raw, "alpha")
    by_pat = {t.pattern: t.kind for t in parsed}
    assert by_pat == {
        "bar.py": TouchKind.EXACT,
        "baz/*.py": TouchKind.GLOB,
        "docs/api/": TouchKind.DIR_PREFIX,
        "foo.py": TouchKind.EXACT,
        "src/a.py": TouchKind.EXACT,
    }
    assert all(t.repo_id == "alpha" for t in parsed)


def test_bracket_glob_survives_annotation_stripping() -> None:
    raw = ["src/file[12].py [new]", "src/other[ab].py (updated)", "[]", "plain.py (new) [extra]"]
    parsed = parse_touches(raw, "alpha")
    by_pat = {t.pattern: t.kind for t in parsed}
    assert by_pat == {
        "plain.py": TouchKind.EXACT,
        "src/file[12].py": TouchKind.GLOB,
        "src/other[ab].py": TouchKind.GLOB,
    }


def test_glob_pair_conflicts_on_shared_future_path() -> None:
    t1 = NormalizedTouch("alpha", "src/foo_*.py", TouchKind.GLOB)
    t2 = NormalizedTouch("alpha", "src/*_bar.py", TouchKind.GLOB)
    assert touches_overlap(t1, t2)

    t3 = NormalizedTouch("alpha", "src/file[12].py", TouchKind.GLOB)
    t4 = NormalizedTouch("alpha", "src/file[23].py", TouchKind.GLOB)
    t5 = NormalizedTouch("alpha", "src/file[34].py", TouchKind.GLOB)
    assert touches_overlap(t3, t4)
    assert not touches_overlap(t3, t5)

    t_py = NormalizedTouch("alpha", "src/*.py", TouchKind.GLOB)
    t_md = NormalizedTouch("alpha", "src/*.md", TouchKind.GLOB)
    t_test = NormalizedTouch("alpha", "tests/*.py", TouchKind.GLOB)
    assert not touches_overlap(t_py, t_md)
    assert not touches_overlap(t_py, t_test)

    p1 = _plan("p1", priority="P1", touches=["src/foo_*.py"])
    p2 = _plan("p2", priority="P2", touches=["src/*_bar.py"])
    res = compute_schedule(_snap([p1, p2]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p1)] == 1
    assert wmap[plan_key(p2)] == 2
    assert any(c.kind == "file" and not c.directed for c in res.conflicts)
    assert plan_key(p2) in res.waves[1].blockers


def test_dir_prefix_and_glob_overlap_rules() -> None:
    p1 = _plan("p1", priority="P1", touches=["src/api/"])
    p2 = _plan("p2", priority="P2", touches=["src/api/routes.py"])
    p3 = _plan("p3", priority="P2", touches=["src/ui/button.py"])
    res = compute_schedule(_snap([p1, p2, p3]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p1)] == 1
    assert wmap[plan_key(p3)] == 1
    assert wmap[plan_key(p2)] == 2
    assert any("src/api/" in b for b in res.waves[1].blockers[plan_key(p2)])


def test_target_repo_reservation_overrides_disjoint_touches() -> None:
    p1 = _plan("p1", root="/repos/alpha", repo_id="alpha", priority="P1", touches=["a.py"], target_repos=["beta"])
    p2 = _plan("p2", root="/repos/beta", repo_id="beta", priority="P2", touches=["b.py"])
    res = compute_schedule(_snap([p1, p2]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p1)] == 1
    assert wmap[plan_key(p2)] == 2
    repo_edges = [c for c in res.conflicts if c.kind == "repo"]
    assert len(repo_edges) == 1
    assert "beta" in repo_edges[0].detail


def test_two_plans_reserving_same_third_target_repo_serialize() -> None:
    repos = [RepoInfo("/repos/a", "a"), RepoInfo("/repos/b", "b"), RepoInfo("/repos/shared", "shared")]
    p1 = _plan("p1", root="/repos/a", repo_id="a", priority="P1", touches=["x.py"], target_repos=["SHARED"])
    p2 = _plan("p2", root="/repos/b", repo_id="b", priority="P2", touches=["y.py"], target_repos=["shared"])
    res = compute_schedule(_snap([p1, p2], repos=repos))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p1)] == 1
    assert wmap[plan_key(p2)] == 2
    assert any(c.kind == "repo" and "shared" in c.detail for c in res.conflicts)


def test_target_repo_alias_unknown_and_duplicate_basename_zero_plans(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"repo_aliases": {"gb": "gearbox"}}), encoding="utf-8")
    repos = [
        RepoInfo("/repos/gearbox", "gearbox"),
        RepoInfo("/repos/other", "other"),
        RepoInfo("/a/dup", "dup"),
        RepoInfo("/b/dup", "dup"),
    ]
    p_alias = _plan("p-alias", root="/repos/other", repo_id="other", priority="P1", target_repos=["GB"])
    p_gb = _plan("p-gb", root="/repos/gearbox", repo_id="gearbox", priority="P2", touches=["x.py"])
    p_unk = _plan("p-unk", root="/repos/other", repo_id="other", target_repos=["ghost"])
    p_amb = _plan("p-amb", root="/repos/other", repo_id="other", target_repos=["dup"])

    res = compute_schedule(_snap([p_alias, p_gb, p_unk, p_amb], repos=repos), config_path=cfg)
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p_alias)] == 1
    assert wmap[plan_key(p_gb)] == 2
    assert plan_key(p_unk) in res.blocked
    assert plan_key(p_amb) in res.blocked
    assert any("unknown_target_repo" in d for d in res.diagnostics)
    assert any("ambiguous_target_repo" in d for d in res.diagnostics)


def test_in_flight_disjoint_waiters_share_wave_2_and_keep_blockers() -> None:
    running = _plan("run", state=LifecycleState.IN_FLIGHT, touches=["a.py", "b.py"])
    w1 = _plan("w1", priority="P1", touches=["a.py"])
    w2 = _plan("w2", priority="P2", touches=["b.py"])
    res = compute_schedule(_snap([running, w1, w2]))
    assert plan_key(running) in res.in_flight
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(w1)] == 2
    assert wmap[plan_key(w2)] == 2
    wave2 = next(w for w in res.waves if w.wave_number == 2)
    assert any("in-flight" in b and "a.py" in b for b in wave2.blockers[plan_key(w1)])
    assert any("in-flight" in b and "b.py" in b for b in wave2.blockers[plan_key(w2)])


def test_in_flight_waiters_that_conflict_use_separate_waves() -> None:
    running = _plan("run", state=LifecycleState.IN_FLIGHT, touches=["shared.py"])
    w1 = _plan("w1", priority="P1", touches=["shared.py"])
    w2 = _plan("w2", priority="P2", touches=["shared.py"])
    res = compute_schedule(_snap([running, w1, w2]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(w1)] == 2
    assert wmap[plan_key(w2)] == 3
    wave2 = next(w for w in res.waves if w.wave_number == 2)
    wave3 = next(w for w in res.waves if w.wave_number == 3)
    assert any("in-flight" in b for b in wave2.blockers[plan_key(w1)])
    assert any("in-flight" in b for b in wave3.blockers[plan_key(w2)])
    assert any("w1" in b for b in wave3.blockers[plan_key(w2)])


def test_in_flight_ambiguous_target_reserves_all_candidates() -> None:
    repos = [RepoInfo("/repos/main", "main"), RepoInfo("/a/dup", "dup"), RepoInfo("/b/dup", "dup")]
    running = _plan("run", root="/repos/main", repo_id="main", state=LifecycleState.IN_FLIGHT, target_repos=["dup"])
    p_a = _plan("pa", root="/a/dup", repo_id="dup", touches=["x.py"])
    p_b = _plan("pb", root="/b/dup", repo_id="dup", touches=["y.py"])
    res = compute_schedule(_snap([running, p_a, p_b], repos=repos))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p_a)] == 2
    assert wmap[plan_key(p_b)] == 2
    assert any("ambiguous_target_repo" in d for d in res.diagnostics)


def test_in_flight_unknown_target_holds_ready_plans_in_blocked() -> None:
    running = _plan("run", state=LifecycleState.IN_FLIGHT, target_repos=["ghost"])
    ready = _plan("r1", touches=["unrelated.py"])
    res = compute_schedule(_snap([running, ready]))
    assert res.waves == []
    assert plan_key(ready) in res.blocked
    assert any("unknown_target_repo" in b for b in res.blocked_reasons[plan_key(ready)])


def test_closed_target_satisfies_dependency_without_entering_a_wave() -> None:
    plan_a = _plan("plan-a", state=LifecycleState.READY, depends_on_plans=["plan-b"])
    plan_b = _plan("plan-b", state=LifecycleState.CLOSED, depends_on_plans=["plan-a"])
    res = compute_schedule(_snap([plan_a, plan_b]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(plan_a)] == 1
    assert plan_key(plan_b) not in wmap
    assert plan_key(plan_b) in res.closed
    assert res.cycles == []


def test_needs_closeout_still_blocks_downstream_and_missing_dep_blocks() -> None:
    nc = _plan("nc", state=LifecycleState.NEEDS_CLOSEOUT)
    waiter = _plan("waiter", depends_on_plans=["nc"])
    missing = _plan("missing", depends_on_plans=["does-not-exist"])
    res = compute_schedule(_snap([nc, waiter, missing]))
    assert plan_key(nc) in res.closeout
    assert plan_key(waiter) in res.blocked
    assert any("needs_closeout" in b for b in res.blocked_reasons[plan_key(waiter)])
    assert plan_key(missing) in res.blocked
    assert any("missing_dependency" in d for d in res.diagnostics)


def test_ambiguous_dependency_blocks_with_closed_candidate() -> None:
    repos = [RepoInfo("/repos/a", "a"), RepoInfo("/repos/b", "b"), RepoInfo("/repos/c", "c")]
    dep_closed = _plan("shared", root="/repos/a", repo_id="a", state=LifecycleState.CLOSED)
    dep_ready = _plan("shared", root="/repos/b", repo_id="b", state=LifecycleState.READY)
    consumer = _plan("consumer", root="/repos/c", repo_id="c", depends_on_plans=["shared"])
    res = compute_schedule(_snap([dep_closed, dep_ready, consumer], repos=repos))
    assert plan_key(consumer) in res.blocked
    amb = [d for d in res.diagnostics if "ambiguous_dependency" in d]
    assert len(amb) == 1
    assert "a/shared, b/shared" in amb[0]


def test_qualified_dependency_ambiguous_repo_with_zero_plans_blocks() -> None:
    repos = [
        RepoInfo("/repos/main", "main"),
        RepoInfo("/a/dup", "dup"),
        RepoInfo("/b/dup", "dup"),
    ]
    only_target = _plan("tgt", root="/a/dup", repo_id="dup", state=LifecycleState.CLOSED)
    consumer = _plan("consumer", root="/repos/main", repo_id="main", depends_on_plans=["dup/tgt"])
    res = compute_schedule(_snap([only_target, consumer], repos=repos))
    assert plan_key(consumer) in res.blocked
    assert any("ambiguous_dependency" in d for d in res.diagnostics)


def test_bare_slug_prefers_same_repo_and_open_cycle_detected() -> None:
    repos = [RepoInfo("/repos/a", "a"), RepoInfo("/repos/b", "b")]
    local_closed = _plan("dep", root="/repos/a", repo_id="a", state=LifecycleState.CLOSED)
    foreign_ready = _plan("dep", root="/repos/b", repo_id="b", state=LifecycleState.READY)
    local_consumer = _plan("cons", root="/repos/a", repo_id="a", depends_on_plans=["dep"])
    cyc1 = _plan("cyc1", root="/repos/a", repo_id="a", depends_on_plans=["cyc2"])
    cyc2 = _plan("cyc2", root="/repos/a", repo_id="a", depends_on_plans=["cyc1"])

    res = compute_schedule(_snap([local_closed, foreign_ready, local_consumer, cyc1, cyc2], repos=repos))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(local_consumer)] == 1
    assert plan_key(cyc1) in res.blocked
    assert plan_key(cyc2) in res.blocked
    assert len(res.cycles) == 1
    assert any("dependency_cycle" in d for d in res.diagnostics)


def test_same_slug_cross_repo_tie_is_input_order_independent() -> None:
    repos = [
        RepoInfo("/tmp/a/app", "app"),
        RepoInfo("/tmp/b/app", "app"),
        RepoInfo("/tmp/common", "common"),
    ]
    pa = _plan("shared", root="/tmp/a/app", repo_id="app", priority="P2", created="2026-11-30", total_sessions=2, target_repos=["common"])
    pb = _plan("shared", root="/tmp/b/app", repo_id="app", priority="P2", created="2026-11-30", total_sessions=2, target_repos=["common"])

    res_fwd = compute_schedule(_snap([pa, pb], repos=repos))
    res_rev = compute_schedule(_snap([pb, pa], repos=list(reversed(repos))))

    assert _wave_map(res_fwd.waves) == {plan_key(pa): 1, plan_key(pb): 2}
    assert _wave_map(res_rev.waves) == {plan_key(pa): 1, plan_key(pb): 2}
    assert res_fwd.waves[1].blockers == res_rev.waves[1].blockers
    assert to_deterministic_json(res_fwd.snapshot) == to_deterministic_json(res_rev.snapshot)


def test_unsafe_snapshot_guard_emits_no_waves() -> None:
    p1 = _plan("p1", touches=["a.py"])
    snap = _snap([p1], scheduling_unsafe=True, diagnostics=["tear detected twice"])
    out = schedule_board(snap)
    assert out.scheduling_unsafe is True
    assert out.waves == []
    assert "tear detected twice" in out.diagnostics


def test_spec_relations_override_stale_manifest(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    plan_dir = repo / "_plans" / "p-override"
    plan_dir.mkdir(parents=True)
    (plan_dir / "manifest.json").write_text(json.dumps({
        "slug": "p-override",
        "title": "Override test",
        "sessions": [{"id": "s01"}],
        "target_repos": ["nonexistent-stale-repo"],
        "depends_on_plans": ["stale-missing-dep"],
    }), encoding="utf-8")
    spec: dict[str, Any] = {
        "slug": "p-override",
        "title": "Override test",
        "items": [{"id": "i1", "touches": ["src/app.py"]}],
    }
    sha = cb._hardening_banner().compute_spec_hash(spec)
    spec["hardening"] = {
        "timestamp": "2026-11-30T10:00:00Z",
        "blockers_remaining": 0,
        "recommend_exit_now": True,
        "spec_sha256": sha,
        "mode": "quick",
    }
    (plan_dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (plan_dir / "PLAN.html").write_text(
        '<article class="session" data-session="s01" data-status="TODO"></article>',
        encoding="utf-8",
    )

    collected = collect_board([str(tmp_path)], cache_path=tmp_path / "cache.json")
    assert len(collected.plans) == 1
    assert collected.plans[0].target_repos is None
    assert collected.plans[0].depends_on_plans is None

    res = compute_schedule(collected)
    assert len(res.waves) == 1
    assert res.waves[0].wave_number == 1
    assert res.blocked == []


def test_ready_dependency_blocks_until_closed_and_orders_all_lanes() -> None:
    p1 = _plan("p1", priority="P2", touches=["a.py"])
    p2 = _plan("p2", priority="P0", touches=["b.py"], depends_on_plans=["p1"])
    inf = _plan("inf", state=LifecycleState.IN_FLIGHT, touches=["c.py"])
    harden = _plan("h1", state=LifecycleState.UNHARDENED)
    closeout = _plan("c1", state=LifecycleState.NEEDS_CLOSEOUT)
    closed = _plan("done", state=LifecycleState.CLOSED)

    res = compute_schedule(_snap([p2, p1, inf, harden, closeout, closed]))
    wmap = _wave_map(res.waves)
    assert wmap == {plan_key(p1): 1}
    assert plan_key(p2) not in wmap
    assert plan_key(p2) in res.blocked
    assert any("dependency" in b and "p1" in b for b in res.blocked_reasons[plan_key(p2)])
    assert res.in_flight == [plan_key(inf)]
    assert res.harden_unblock == [plan_key(harden)]
    assert res.closeout == [plan_key(closeout)]
    assert res.closed == [plan_key(closed)]


def test_missing_canonical_root_raises() -> None:
    bad = _plan("bad", root="")
    with pytest.raises(ValueError, match="canonical_primary_repo_root"):
        compute_schedule(_snap([bad], repos=[]))


def test_comma_inside_annotations_backticks_and_globs() -> None:
    assert parse_touches("a.py (new, edited)", "r") == [
        NormalizedTouch("r", "a.py", TouchKind.EXACT),
    ]
    assert parse_touches("`a.py` (new)", "r") == [
        NormalizedTouch("r", "a.py", TouchKind.EXACT),
    ]
    assert parse_touches("foo.py [new, edited]", "r") == [
        NormalizedTouch("r", "foo.py", TouchKind.EXACT),
    ]
    assert parse_touches("a[1,2].py, b.py (x, y); c.py [m, n]", "r") == [
        NormalizedTouch("r", "a[1,2].py", TouchKind.GLOB),
        NormalizedTouch("r", "b.py", TouchKind.EXACT),
        NormalizedTouch("r", "c.py", TouchKind.EXACT),
    ]


def test_annotated_comma_touch_triggers_wave_conflict_and_in_flight_block() -> None:
    p1 = _plan("p1", priority="P1", touches=["CLAUDE.md (digest block, extra)"])
    p2 = _plan("p2", priority="P2", touches=["CLAUDE.md"])
    res_ready = compute_schedule(_snap([p1, p2]))
    assert _wave_map(res_ready.waves) == {plan_key(p1): 1, plan_key(p2): 2}
    assert any(c.kind == "file" and "CLAUDE.md" in c.detail for c in res_ready.conflicts)

    running = _plan("run", state=LifecycleState.IN_FLIGHT, touches=["CLAUDE.md (digest block, extra)"])
    waiter = _plan("waiter", priority="P1", touches=["CLAUDE.md"])
    res_inf = compute_schedule(_snap([running, waiter]))
    assert _wave_map(res_inf.waves) == {plan_key(waiter): 2}
    assert any("in-flight" in b and "CLAUDE.md" in b for b in res_inf.waves[0].blockers[plan_key(waiter)])


def test_absolute_and_tilde_touches_resolve_relative_to_repo_root() -> None:
    p_abs = _plan("p-abs", root="/r", repo_id="r", priority="P1", touches=["/r/scripts/x.py"])
    p_rel = _plan("p-rel", root="/r", repo_id="r", priority="P2", touches=["scripts/x.py"])
    p_out = _plan("p-out", root="/r", repo_id="r", priority="P2", touches=["/repo/scripts/x.py", "/r/../other/x.py"])
    res = compute_schedule(_snap([p_abs, p_rel, p_out]))
    wmap = _wave_map(res.waves)
    assert wmap[plan_key(p_abs)] == 1
    assert wmap[plan_key(p_out)] == 1
    assert wmap[plan_key(p_rel)] == 2
    assert any(c.kind == "file" and "scripts/x.py" in c.detail for c in res.conflicts)

    home_root = str(Path.home() / "r")
    p_tilde = _plan("p-tilde", root=home_root, repo_id="r", priority="P1", touches=["~/r/scripts/x.py"])
    p_home_rel = _plan("p-home-rel", root=home_root, repo_id="r", priority="P2", touches=["scripts/x.py"])
    res_home = compute_schedule(_snap([p_tilde, p_home_rel]))
    assert _wave_map(res_home.waves) == {plan_key(p_tilde): 1, plan_key(p_home_rel): 2}


def test_nested_annotations_and_unbalanced_delimiters_parse() -> None:
    assert parse_touches("x.py (see (y))", "r") == [
        NormalizedTouch("r", "x.py", TouchKind.EXACT),
    ]
    assert parse_touches("x.py [a [b]]", "r") == [
        NormalizedTouch("r", "x.py", TouchKind.EXACT),
    ]
    assert parse_touches("x.py (see (y)) [new]", "r") == [
        NormalizedTouch("r", "x.py", TouchKind.EXACT),
    ]
    assert parse_touches("x.py (see (y)), z.py", "r") == [
        NormalizedTouch("r", "x.py", TouchKind.EXACT),
        NormalizedTouch("r", "z.py", TouchKind.EXACT),
    ]
    assert parse_touches("x[.py, z.py", "r") == [
        NormalizedTouch("r", "x[.py", TouchKind.GLOB),
        NormalizedTouch("r", "z.py", TouchKind.EXACT),
    ]
    assert parse_touches("x(.py, z.py", "r") == [
        NormalizedTouch("r", "x(.py", TouchKind.EXACT),
        NormalizedTouch("r", "z.py", TouchKind.EXACT),
    ]
    assert parse_touches("a.py (new, edited), b.py", "r") == [
        NormalizedTouch("r", "a.py", TouchKind.EXACT),
        NormalizedTouch("r", "b.py", TouchKind.EXACT),
    ]
    assert parse_touches("src/file[12].py [new, [inner]]", "r") == [
        NormalizedTouch("r", "src/file[12].py", TouchKind.GLOB),
    ]
    assert parse_touches("src/file[12]", "r") == [
        NormalizedTouch("r", "src/file[12]", TouchKind.GLOB),
    ]


def test_nested_annotation_and_unbalanced_delimiter_in_flight_block() -> None:
    inf_x = _plan("inf-x", state=LifecycleState.IN_FLIGHT, touches=["x.py"])
    ready_nested = _plan("ready-nested", priority="P1", touches=["x.py (see (y))"])
    res_x = compute_schedule(_snap([inf_x, ready_nested]))
    assert _wave_map(res_x.waves) == {plan_key(ready_nested): 2}
    assert any("in-flight" in b and "x.py" in b for b in res_x.waves[0].blockers[plan_key(ready_nested)])

    inf_z = _plan("inf-z", state=LifecycleState.IN_FLIGHT, touches=["z.py"])
    ready_unbal_bracket = _plan("ready-bracket", priority="P1", touches=["x[.py, z.py"])
    ready_unbal_paren = _plan("ready-paren", priority="P1", touches=["x(.py, z.py"])
    res_z = compute_schedule(_snap([inf_z, ready_unbal_bracket, ready_unbal_paren]))
    wmap_z = _wave_map(res_z.waves)
    assert wmap_z[plan_key(ready_unbal_bracket)] >= 2
    assert wmap_z[plan_key(ready_unbal_paren)] >= 2
    assert all(w.wave_number != 1 for w in res_z.waves)
    blockers_by_plan = {k: v for w in res_z.waves for k, v in w.blockers.items()}
    assert any("in-flight" in b and "z.py" in b for b in blockers_by_plan[plan_key(ready_unbal_bracket)])
    assert any("in-flight" in b and "z.py" in b for b in blockers_by_plan[plan_key(ready_unbal_paren)])


def test_open_ready_and_in_flight_prerequisites_block_dependents_out_of_waves() -> None:
    p_ready = _plan("prereq-ready", state=LifecycleState.READY, touches=["a.py"])
    p_inf = _plan("prereq-inf", state=LifecycleState.IN_FLIGHT, touches=["b.py"])
    dep_ready = _plan("dep-on-ready", state=LifecycleState.READY, touches=["c.py"], depends_on_plans=["prereq-ready"])
    dep_inf = _plan("dep-on-inf", state=LifecycleState.READY, touches=["d.py"], depends_on_plans=["prereq-inf"])

    res = compute_schedule(_snap([p_ready, p_inf, dep_ready, dep_inf]))
    wmap = _wave_map(res.waves)
    assert wmap == {plan_key(p_ready): 1}
    assert plan_key(dep_ready) in res.blocked
    assert plan_key(dep_inf) in res.blocked
    assert plan_key(dep_ready) not in wmap
    assert plan_key(dep_inf) not in wmap


def test_dependency_cycle_emits_directed_order() -> None:
    pa = _plan("a", depends_on_plans=["c"])
    pc = _plan("c", depends_on_plans=["b"])
    pb = _plan("b", depends_on_plans=["a"])
    res = compute_schedule(_snap([pa, pb, pc]))
    cyc_diags = [d for d in res.diagnostics if d.startswith("dependency_cycle:")]
    assert cyc_diags == ["dependency_cycle: alpha/a -> alpha/c -> alpha/b -> alpha/a"]


def test_recursive_glob_matches_root_level_and_nested_paths() -> None:
    t_glob = NormalizedTouch("alpha", "**/AGENTS.md", TouchKind.GLOB)
    t_root = NormalizedTouch("alpha", "AGENTS.md", TouchKind.EXACT)
    t_nested = NormalizedTouch("alpha", "docs/AGENTS.md", TouchKind.EXACT)
    t_other = NormalizedTouch("alpha", "fooAGENTS.md", TouchKind.EXACT)
    assert touches_overlap(t_glob, t_root)
    assert touches_overlap(t_glob, t_nested)
    assert not touches_overlap(t_glob, t_other)

    running = _plan("run", state=LifecycleState.IN_FLIGHT, touches=["**/AGENTS.md"])
    root_plan = _plan("root-agents", priority="P1", touches=["AGENTS.md"])
    res = compute_schedule(_snap([running, root_plan]))
    assert _wave_map(res.waves) == {plan_key(root_plan): 2}


def test_touch_path_normalization_collapses_dotdot_and_case_on_case_insensitive_fs(tmp_path: Path) -> None:
    import os

    running = _plan("run", root=str(tmp_path), state=LifecycleState.IN_FLIGHT, touches=["scripts/plan_board/model.py"])
    dotdot = _plan("dotdot", root=str(tmp_path), priority="P1", touches=["scripts/plan_board/../plan_board/model.py"])
    res_dd = compute_schedule(_snap([running, dotdot]))
    assert _wave_map(res_dd.waves) == {plan_key(dotdot): 2}

    repo_root_touch = _plan("root-dotdot", root=str(tmp_path), priority="P1", touches=["scripts/../"])
    res_root = compute_schedule(_snap([running, repo_root_touch]))
    assert _wave_map(res_root.waves) == {plan_key(repo_root_touch): 2}

    for dot_pat in ("./", "./.", "././"):
        dot_plan = _plan("dot-root", root=str(tmp_path), priority="P1", touches=[dot_pat])
        assert _wave_map(compute_schedule(_snap([running, dot_plan])).waves) == {plan_key(dot_plan): 2}

    probe = tmp_path / "CaseProbe.txt"
    probe.write_text("x\n", encoding="utf-8")
    is_ci_fs = False
    try:
        is_ci_fs = os.path.samefile(probe, tmp_path / "caseprobe.txt")
    except OSError:
        is_ci_fs = False
    if is_ci_fs:
        upper = _plan("upper", root=str(tmp_path), priority="P1", touches=["scripts/plan_board/MODEL.PY"])
        res_ci = compute_schedule(_snap([running, upper]))
        assert _wave_map(res_ci.waves) == {plan_key(upper): 2}
