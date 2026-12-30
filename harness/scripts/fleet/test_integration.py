"""End to end: planted plans -> snapshot.py -> render.py -> index.html.

Plants one REAL repo holding a plan for each of the five decision kinds, runs the
two entry points as subprocesses (HOME points at an empty temp dir, so the other
collectors read nothing of this machine), and asserts every planted decision
is counted on the rendered overview.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import render  # noqa: E402
import test_collect_plans as tcp  # noqa: E402  ponytail: reuse its real-plan planter

KINDS = {"post_session", "verifier_park", "pre_dispatch", "halt", "land_ack"}


def _plant_park_and_land(root):
    """Add the two kinds the collector test does not plant for real."""
    sys.path[:0] = [str(tcp.REPO / "skills" / "plan-execute" / "scripts"),
                    str(tcp.REPO / "skills" / "plan-builder" / "scripts")]
    try:
        import article_block as ab
        import build_plan
        import land_state as lst
        import plan_worktree as pwt
        import ship_state_io as ssio
    finally:
        del sys.path[:2]

    park = root / "_plans" / "park"
    build_plan.build(tcp._spec(tcp._two_sessions()), park, project_root=str(root))
    ab.apply_mutation(park / "PLAN.html", "s01", status="AWAITS_REVIEW", note="parked on box")
    ssio.durable_write_json(park / "_verify_state" / "s01.json", {"on_box_review": {
        "reason": "touches the live index", "parked_at": "2026-09-10T10:00:00Z"}})

    land = root / "_plans" / "landing"
    build_plan.build(tcp._spec(tcp._two_sessions()), land, project_root=str(root))
    real_root = Path(root).resolve()
    slug = pwt.plan_slug(land.resolve())
    pwt._write_claim(real_root, slug, {"branch": "plan/landing", "path": str(real_root),
                                       "default_branch": "main"})
    ssio.durable_write_json(lst.state_path(real_root, slug), {
        "state": "awaiting_review", "land_path": "/tmp/land-wt",
        "park": {"kind": "gate-on-box-verification", "at": "2026-09-11T10:00:00Z"}})


def _run(args, env, cwd):
    r = subprocess.run([sys.executable, *args], cwd=cwd, env=env, capture_output=True,
                       text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    return r


@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    root = tmp_path_factory.mktemp("fleetrepo")
    home = tmp_path_factory.mktemp("home")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PLAN_EXECUTE_SKIP_BROWSER_CHECKS", "1")
        tcp._plant_real_repo(root)
        _plant_park_and_land(root)
    config = home / "fleet.config.json"
    config.write_text(json.dumps({"run_py": tcp.RUN_PY, "cost_repos": [],
                                  "repos": [{"name": "fx", "path": str(root), "kind": "dev"}]}))
    env = {**os.environ, "HOME": str(home), "PLAN_EXECUTE_SKIP_BROWSER_CHECKS": "1"}
    snap_path, site = home / "snapshot.json", home / "site"
    _run([str(HERE / "snapshot.py"), "--config", str(config), "--out", str(snap_path)], env, home)
    _run([str(HERE / "render.py"), "--snapshot", str(snap_path), "--out", str(site)], env, home)
    return {"snap": json.loads(snap_path.read_text()), "site": site, "env": env, "home": home}


def test_every_planted_kind_is_collected(e2e):
    snap = e2e["snap"]
    assert not [f for f in snap["collector_failures"] if f.startswith("collect_plans")]
    got = sorted((d["plan"], d["kind"]) for d in snap["decisions"])
    assert got == [("halted", "halt"), ("landing", "land_ack"), ("park", "verifier_park"),
                   ("post", "post_session"), ("pre", "pre_dispatch")]
    assert {d["kind"] for d in snap["decisions"]} == KINDS


def test_the_projects_page_counts_no_planted_decision(e2e):
    html = (e2e["site"] / "index.html").read_text(encoding="utf-8")
    assert "questions from plans" not in html and not (e2e["site"] / "decisions.html").exists()


def test_the_cli_default_reads_the_live_snapshot(e2e):
    """No --snapshot must mean ~/.gearbox-state/fleet/snapshot.json, never the fixture.

    Until 2026-09-16 the default WAS the fixture, so `fleet render` and the bare
    `fleet` command rendered demo projects and a made-up API total over the real
    machine's. Nothing said so: the page looked right and described nothing.
    """
    live = e2e["home"] / ".gearbox-state" / "fleet" / "snapshot.json"
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text(json.dumps(e2e["snap"]), encoding="utf-8")
    site = e2e["home"] / "default-site"
    _run([str(HERE / "render.py"), "--out", str(site)], e2e["env"], e2e["home"])
    html = (site / "index.html").read_text(encoding="utf-8")
    assert "Every repository" in html and "questions from plans" not in html
    assert e2e["snap"]["repos"] and all(">%s</a></h3>" % r["name"] in html for r in e2e["snap"]["repos"])  # vacuous-ok: the list is asserted non-empty first
    fixture = render.load(HERE / "fixtures" / "snapshot.realistic.json")
    planted = {r["name"] for r in fixture["repos"]} - {r["name"] for r in e2e["snap"]["repos"]}
    assert planted and not [p for p in planted if ">%s</a></h3>" % p in html], "the fixture leaked in"
