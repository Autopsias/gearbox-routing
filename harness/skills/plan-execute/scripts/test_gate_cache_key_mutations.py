"""A saved gate pass is not used after an input changed: one input per row, both land lanes.

The real key builders and cache lookups run (`land_gate.step_gate`, `land_pr._gates`,
`_resolve_all`, `_gate_set_digest`); git, the gate process and the state file are faked. The land
lane's reset on a new key (`land_regate`) is faked away, so the key alone must refuse the record.
Rows for inputs that were already keyed carry the planted fault that drops them from the key.
"""
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import land_gate as lgt  # noqa: E402
import land_pr  # noqa: E402
import review_context as rvs  # noqa: E402

GATE_PY = "skills/plan-execute/scripts/land_gate.py"
PR_PY = "skills/plan-execute/scripts/land_pr.py"
ALLOW = [rvs.BASE_ENV, rvs.EXCLUDE_ENV, rvs.RULE_ENV, rvs.HARNESS_ENV]


@pytest.fixture
def world(tmp_path, monkeypatch):
    ssot = tmp_path / "routing.yaml"
    ssot.write_text("model: one\n")
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(ssot))
    w: dict[str, Any] = {"gate": {"name": "gate:g1", "kind": "argv", "argv": ["python3", "llm_review_gate.py"], "cwd": str(tmp_path),
                  "env_allowlist": list(ALLOW), "timeout": 60, "indeterminate_exit": 2},
         "gid": "g1", "extra": {}, "expected": "base1", "plan_head": "head1", "merge_sha": "merge1",
         "tree": "tree1", "excluded": [], "rule": None, "harness": "claude", "ssot": ssot, "runs": [],
         "dir": tmp_path}

    def ran(plan_dir, ctx, st, gid, g, cwd, *a, **kw):
        w["runs"].append(gid)
        return {"gate_id": gid, "outcome": "pass"}

    def fake(mod, **names):
        for name, value in names.items():
            monkeypatch.setattr(mod, name, value)

    fake(lgt.mio, load_manifest=lambda d: {"land_blocking_rule": w["rule"]})
    fake(lgt.rvs, land_harness=lambda d: w["harness"])
    fake(lgt.lal, at_land_gates=lambda *a: [], registry=lambda *a: {}, origin_registry=lambda *a: {},
         brief_note=lambda *a: None)
    fake(lgt.shp, resolve_gate=lambda d, gid, s: {w["gid"]: w["gate"], **w["extra"]}[gid], eval_gates=lambda d: {})
    fake(lgt.lst, union_gates=lambda m: [w["gid"], *w["extra"]], level_covered=lambda *a: {},
         save=lambda *a: None)
    fake(lgt, _run_argv_gate=ran, save=lambda *a: None, _surface=lambda *a: ["f"],
         gate_cwd=lambda declared, *a: str(tmp_path), _verdict=lambda *a: None)
    fake(lgt.lrg, precheck=lambda *a, **k: None, apply_or_reuse=lambda *a: None)
    fake(lgt.lsg, settle=lambda *a: None, green=lambda *a: None)
    fake(lgt.lg, renew_or_park=lambda *a: None)
    fake(lgt.lld, run_with_retry=lambda p, c, s, gid, g, run, cwd, **k: run(p, c, s, gid, g, cwd),
         retry=lambda c, s, gid, g, rec, **k: rec)
    fake(lgt.al, try_auto_on_box_claude=lambda p, c, s, gid, cwd, rec, *a, **k: rec,
         clear_opted_in_on_box_hold=lambda *a, **k: False)
    fake(lgt.lrd, note_round_start=lambda *a: False)
    fake(lgt.lc, drop_unsettled=lambda *a: None)
    fake(lgt.rsi, log_event=lambda *a, **k: None)
    fake(lgt.lrp, repair=lambda *a: None)
    fake(lgt.lfk, flake_hold=lambda *a: None, unrepaired=lambda *a: None, record=lambda *a, **k: None)
    fake(land_pr, _unchanged=lambda *a: None)
    fake(land_pr.lpt, tree_id=lambda *a: w["tree"], excludes=lambda *a: ["_plans/p", *w["excluded"]])
    fake(land_pr.lpc, prepare_gates=lambda *a: {})
    fake(land_pr.lpr, local_gate_repair=lambda *a: None)
    return w


def land_lane(w, st):
    st.update(expected=w["expected"], plan_head=w["plan_head"], merge_sha=w["merge_sha"], land_path=str(w["dir"]))
    lgt.step_gate(w["dir"], {"slug": "p", "plan_tree": str(w["dir"])}, st)


def pr_lane(w, st):
    st["reviewed_sha"] = w["plan_head"]
    return land_pr._gates(w["dir"], {"slug": "p", "plan_tree": str(w["dir"])}, st, w["expected"])


def set_(key, value):
    return lambda w: w.__setitem__(key, value)


def gate_(key, value):
    return lambda w: w["gate"].__setitem__(key, value)


def after(before, change):
    """A change whose first run already starts from `before`."""
    change.before = before
    return change


def plant(old, new, path=GATE_PY):
    return pytest.mark.planted(path, old, new)


LAND_KEY = "key = f\"{st['expected']}:{st.get('plan_head')}:{st.get('merge_sha')}:{set_key}\""
PR_KEY = "key = f\"{base}:{lpt.tree_id(tested, Stop)}:"
FIELDS = '("queue_wait_max", "path_bound", "key_inputs")'
SETTINGS = [
    ("argv", gate_("argv", ["llm_review_gate.py", "-x"]), plant('g.get("kind"), g.get("argv")', 'g.get("kind"), None')),
    ("cwd", gate_("cwd", "/elsewhere"), plant('g.get("cwd"), g.get("skill")', 'None, g.get("skill")')),
    ("timeout", gate_("timeout", 61), plant('g.get("indeterminate_exit"), g.get("timeout")', 'g.get("indeterminate_exit"), None')),
    ("indeterminate", gate_("indeterminate_exit", 3), plant('g.get("indeterminate_exit"), g.get("timeout")', 'None, g.get("timeout")')),
    ("allowlist", gate_("env_allowlist", [*ALLOW, "X"]), plant('sorted(g.get("env_allowlist") or [])', '[]')),
    ("expect", gate_("expect", {"min": 1}), plant('g.get("expect"), g.get("rerun_tests")', 'None, g.get("rerun_tests")')),
    ("expect-null", gate_("expect", None), plant('*(["expect-null"] if', '*([] if')),
    ("rerun-tests", gate_("rerun_tests", {"argv": ["x"]}), plant('g.get("expect"), g.get("rerun_tests")', 'g.get("expect"), None')),
    ("args", gate_("args", "--deep"), plant('*([g["args"]] if "args" in g else [])', '*[]')),
    *[(f, gate_(f, "x"), plant("*filter(None, map(g.get, rg.FIELDS))", "*[]")) for f in lgt.rg.FIELDS],
    ("queue-wait", gate_("queue_wait_max", 5), plant(FIELDS, '("path_bound", "key_inputs")')),
    ("path-bound", gate_("path_bound", 5), plant(FIELDS, '("queue_wait_max", "key_inputs")')),
    ("gate-added", set_("extra", {"g2": {"kind": "argv", "argv": ["true"], "env_allowlist": []}}),
     plant("for gid, g in gates], sort_keys", "for gid, g in gates[:1]], sort_keys")),
    ("review-rule", set_("rule", "block on data loss"), None),
    ("review-rule-changed", after(set_("rule", "block on data loss"), set_("rule", "block on any fault")),
     plant('used["rule"] = rule.strip()', 'used["rule"] = True')),
    ("harness", set_("harness", "codex"), None),
    ("model", lambda w: w["ssot"].write_text("model: two\n"), None),
]


def rows(lane, inputs):
    return [pytest.param(lane, change, id=f"{lane.__name__}-{name}", marks=[mark] if mark else [])
            for name, change, mark in inputs]


@pytest.mark.parametrize("lane,change", [
    *rows(land_lane, [
        ("base", set_("expected", "base2"), plant(LAND_KEY, LAND_KEY.replace("{st['expected']}", ""))),
        ("head", set_("plan_head", "head2"), plant(LAND_KEY, LAND_KEY.replace("{st.get('plan_head')}", ""))),
        ("merged", set_("merge_sha", "merge2"), plant(LAND_KEY, LAND_KEY.replace("{st.get('merge_sha')}", ""))),
        *SETTINGS]),
    *rows(pr_lane, [
        ("base", set_("expected", "base2"), plant(PR_KEY, PR_KEY.replace("{base}", ""), PR_PY)),
        ("tree", set_("tree", "tree2"), plant(PR_KEY, PR_KEY.replace("{lpt.tree_id(tested, Stop)}", ""), PR_PY)),
        ("scope", set_("excluded", ["data/"]), plant("','.join(lpt.excludes(ctx, base))", "''", PR_PY)),
        *SETTINGS]),
])
def test_one_changed_input_runs_the_command_gate_again(world, lane, change):
    st = {}
    getattr(change, "before", lambda w: None)(world)
    lane(world, st)
    assert world["runs"] == ["g1"]
    change(world)
    lane(world, st)
    assert world["runs"].count("g1") == 2


@pytest.mark.parametrize("lane", [
    pytest.param(land_lane, marks=plant('rec.get("outcome") == "pass":\n        return rec', 'rec.get("outcome") == "pass":\n        return None')),
    pytest.param(pr_lane, marks=plant("not reads_record and (rec := lgt._cached_pass", "False and (rec := lgt._cached_pass", PR_PY)),
])
def test_an_unchanged_command_gate_uses_the_saved_pass(world, lane):
    st = {}
    lane(world, st)
    lane(world, st)
    assert world["runs"] == ["g1"]


@pytest.mark.planted(PR_PY, 'reads_record = rvs.EXCLUDE_ENV not in (g.get("env_allowlist") or [])', "reads_record = False")
def test_a_command_gate_that_reads_the_plan_record_never_reuses_a_pass(world):
    world["gate"]["env_allowlist"] = []
    st = {}
    pr_lane(world, st)
    pr_lane(world, st)
    assert world["runs"] == ["g1", "g1"]


def skill_verdict_used(world, change):
    world["gate"] = {"name": "gate:g1", "kind": "skill", "skill": "review", "args": "--a", "timeout": 60}
    st = {}
    first = pr_lane(world, st)
    st["skill_gates"] = {"g1": {"outcome": "pass", "gate_key": first["gate_key"]}}
    change(world)
    return pr_lane(world, st) is None


@pytest.mark.planted(PR_PY, 'if rec and rec.get("gate_key") == key:', "if False:")
def test_an_unchanged_skill_gate_uses_the_saved_verdict(world):
    assert skill_verdict_used(world, lambda w: None)


@pytest.mark.parametrize("change", [
    pytest.param(gate_("skill", "other"), marks=plant('g.get("cwd"), g.get("skill")', 'g.get("cwd"), None'), id="skill"),
    pytest.param(gate_("args", "--b"), marks=plant('*([g["args"]] if "args" in g else [])', "*[]"), id="prompt"),
    pytest.param(set_("tree", "tree2"), marks=plant(PR_KEY, PR_KEY.replace("{lpt.tree_id(tested, Stop)}", ""), PR_PY), id="tree"),
    pytest.param(lambda w: w["ssot"].write_text("model: two\n"), id="model"),
])
def test_one_changed_input_asks_the_skill_gate_again(world, change):
    assert not skill_verdict_used(world, change)


@pytest.mark.planted(GATE_PY, 'return {**g, "key_inputs": used} if used else g', 'return {**g, "key_inputs": used or "none"}')
def test_a_gate_that_uses_no_outside_input_keeps_its_old_key(world):
    world.update(rule="block on data loss", harness="codex")
    world["gate"] = {"kind": "argv", "argv": ["true"], "env_allowlist": []}
    resolved = lgt._resolve_all(world["dir"], {"slug": "p", "plan_tree": str(world["dir"])}, {"land_path": "x", "expected": "b"})
    assert lgt._gate_set_digest(resolved) == lgt._gate_set_digest([("g1", world["gate"])])
