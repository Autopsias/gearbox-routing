"""REL-02 — preflight ordering and unified persistent commit-rework transition.

Exercises real apply -> begin -> verify flows in both manual and --auto modes,
non-isolated preflight ahead of skill-based reviews, argv LLM reviews,
review-first rework rounds, and verify_pass.run_argv, plus the full hard-stop
vs. repairable invariant matrix.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "plan-builder" / "scripts"))

import article_block as ab  # noqa: E402
import auto_policy as ap  # noqa: E402
import build_plan  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
import commit_preflight as cpf  # noqa: E402
import commit_rework as crw  # noqa: E402
import manifest_io as mio  # noqa: E402
import run as runner  # noqa: E402
import run_state_io as rsi  # noqa: E402
import ship_state_io as ssio  # noqa: E402
import verify as vfy  # noqa: E402
import verify_paths as vpaths  # noqa: E402
import verify_query as vq  # noqa: E402
import worktree as wt  # noqa: E402


def _init_git_repo(root: Path) -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "app.py").write_text("VALUE = 1\n")
    (root / ".gitignore").write_text("_plans/\n__pycache__/\n")
    wt.git(["init", "-q", "-b", "main"], root, check=True)
    wt.git(["config", "user.email", "test@example.com"], root, check=True)
    wt.git(["config", "user.name", "Test"], root, check=True)
    wt.git(["add", "-A"], root, check=True)
    wt.git(["commit", "-q", "-m", "initial"], root, check=True)
    return root


def _build_fixture_plan(
    tmp_path: Path, sessions: list[dict], *, gates: dict | None = None,
) -> tuple[Path, Path]:
    root = _init_git_repo(tmp_path / "proj")
    cl = root / ".claude"
    cl.mkdir(parents=True, exist_ok=True)
    (cl / "deploy-targets.json").write_text("{}")
    (cl / "eval-gates.json").write_text(json.dumps(gates or {}))
    items = sorted({iid for s in sessions for iid in s.get("items", [])})
    spec = {
        "title": "Commit Rework Plan",
        "categories": [{"key": "work", "label": "Work"}],
        "items": [{"id": iid, "title": iid.upper(), "category": "work", "touches": "src/app.py"} for iid in items],
        "phases": [],
        "sessions": sessions,
        "infographic": {
            "type": "phase-journey", "title": "t",
            "phases": [{"num": 1, "name": "P1", "items": items[:1]}],
            "anchor_now": {"name": "a", "tagline": "b"},
            "anchor_goal": {"name": "c", "tagline": "d"},
        },
    }
    plan_dir = root / "_plans" / "fixture"
    build_plan.build(spec, plan_dir, project_root=str(root))
    return root, plan_dir


def _write_closeout_file(tmp_path: Path, name: str, session_id: str, items: list[str]) -> Path:
    p = tmp_path / name
    payload = {
        "session": session_id,
        "result": "DONE",
        "items_completed": items,
        "items_blocked": [],
        "notes": {session_id: "finished", **{i: "done" for i in items}},
        "dispatch_next": True,
        "human_checkpoint_reason": None,
    }
    p.write_text(f"<plan-execute-closeout>\n{json.dumps(payload)}\n</plan-execute-closeout>\n")
    return p


def _pf_fail(check_id: str, repairable: bool, excerpt: str) -> dict:
    return {
        "ok": False,
        "checked_paths": ["src/app.py"],
        "checks_run": [check_id],
        "failures": [{"check_id": check_id, "repairable": repairable, "returncode": 1, "excerpt": excerpt}],
        "check_id": check_id,
        "repairable": repairable,
        "excerpt": excerpt,
        "halt_tag": f"[{check_id}] {excerpt}",
    }


def _pf_pass() -> dict:
    return {
        "ok": True, "checked_paths": ["src/app.py"], "checks_run": ["ruff"],
        "failures": [], "check_id": None, "repairable": True, "excerpt": "", "halt_tag": "",
    }


def _events(plan_dir: Path) -> list[dict]:
    nd = plan_dir / "run.ndjson"
    if not nd.is_file():
        return []
    return [json.loads(ln) for ln in nd.read_text().splitlines() if ln.strip()]


def _statuses(plan_dir: Path) -> dict[str, str]:
    return ab.read_all_statuses((plan_dir / "PLAN.html").read_text())


@pytest.mark.parametrize("auto_mode", [False, True], ids=["manual", "auto"])
def test_commit_rework_survives_restart_and_exhausts_once(tmp_path: Path, monkeypatch, auto_mode: bool) -> None:
    """Real apply -> begin -> verify flow in manual AND --auto modes:
    repairable preflight failure persists rework_count & closeout_persisted_at,
    blocks stale_closeout, survives restart, works with `begin --sessions`,
    and exhausts the effective cap ONCE into a fail-closed halt."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    gates = {"adv": {"kind": "skill", "skill": "adversarial-review", "args": ""}}
    # Manual cap is 1; under --auto we override auto_max_rework=2 to prove
    # each mode honors its own effective cap.
    sessions = [{
        "id": "s01", "title": "Isolated Member", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
        "verify": {"gates": ["adv"], "on_fail": "rework", "max_rework": 1},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    manifest = mio.load_manifest(plan_dir)
    paths = wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)
    member_dir = Path(paths["s01"])
    (member_dir / "src" / "app.py").write_text("VALUE = 2\n")
    # Stage a file beforehand to prove unstage_cleanly clears the index while keeping disk edits.
    wt.git(["add", "src/app.py"], member_dir, check=True)

    args = SimpleNamespace(auto=True, auto_max_rework=2) if auto_mode else None
    if auto_mode:
        ap.set_auto_mode(plan_dir, True)
        ap.clock_start(plan_dir, "s01")
    effective_cap = 2 if auto_mode else 1

    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("ruff", True, "src/app.py:1:1: F401 unused import"),
    )
    captured: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))

    # First dispatch -> apply -> repairable rework (1 / effective_cap)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    co1 = _write_closeout_file(tmp_path, "co1.txt", "s01", ["it-1"])
    runner.cmd_apply(plan_dir, "s01", co1, args=args)

    out1 = captured[-1]
    assert out1["action"] == "rework"
    assert out1["check_id"] == "ruff"
    assert out1["attempt"] == 1
    assert out1["max_rework"] == effective_cap
    assert _statuses(plan_dir)["s01"] == "PARTIAL"
    assert _statuses(plan_dir)["it-1"] != "DONE"
    assert (member_dir / "src" / "app.py").read_text() == "VALUE = 2\n"
    assert wt.git(["diff", "--cached", "--name-only"], member_dir)[1] == ""

    # Persisted state survives restart & enforces verify_pass.stale_closeout
    st1 = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    co_disk = cp.load_closeout(plan_dir, "s01")
    assert st1["rework_count"] == 1
    assert st1["outcome"] == "rework"
    assert st1["closeout_persisted_at"] == co_disk["_persisted_at"]
    stale = vfy.verify_begin(plan_dir, "s01", args=args)
    assert stale["action"] == "stale-closeout"

    fb_text = vpaths._feedback_path(plan_dir, "s01").read_text()
    assert "[ruff]" in fb_text
    assert "F401 unused import" in fb_text
    rw_events = [e for e in _events(plan_dir) if e.get("event") == "worktree_commit_rework"]
    assert len(rw_events) == 1 and rw_events[0]["check_id"] == "ruff"

    # Re-dispatch via real `begin --sessions s01` (simulating restart recovery)
    begin_out: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: begin_out.append(obj))
    runner.cmd_begin(plan_dir, ["s01"], args=args)
    assert _statuses(plan_dir)["s01"] == "DOING"
    assert begin_out, "begin --sessions must emit dispatch payload after commit rework"

    # Under --auto (cap=2), attempt 2 reworks once more; attempt 3 exhausts.
    # Under manual (cap=1), attempt 2 exhausts immediately.
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))
    if auto_mode:
        co2 = _write_closeout_file(tmp_path, "co2.txt", "s01", ["it-1"])
        runner.cmd_apply(plan_dir, "s01", co2, args=args)
        assert captured[-1]["action"] == "rework"
        assert captured[-1]["attempt"] == 2
        st2 = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
        assert st2["rework_count"] == 2
        runner.cmd_begin(plan_dir, ["s01"], args=args)

    # Final attempt exhausts the cap ONCE and halts fail-closed immediately.
    co_last = _write_closeout_file(tmp_path, "co_last.txt", "s01", ["it-1"])
    with pytest.raises(SystemExit) as exc_info:
        runner.cmd_apply(plan_dir, "s01", co_last, args=args)
    assert exc_info.value.code == 1
    halt_out = captured[-1]
    assert halt_out["action"] == "halted"
    assert _statuses(plan_dir)["s01"] == "BLOCKED"
    assert _statuses(plan_dir)["it-1"] != "DONE"
    st_final = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    assert st_final["rework_count"] == effective_cap
    assert st_final["outcome"] == "halted"
    assert (rsi.load_state(plan_dir).get("halt") or {}).get("set") is True


def test_non_isolated_preflight_precedes_skill_and_argv_reviews_and_rework_rounds(
    tmp_path: Path, monkeypatch,
) -> None:
    """For non-isolated sessions, run_staged_preflight runs inside verify.py BEFORE
    vq.directive() dispatches skill reviews (adversarial-review), argv LLM reviews,
    AND review-first rework rounds, as well as ahead of verify_pass.run_argv."""
    gates = {
        "adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": ""},
        "llm-review-medium": {"kind": "argv", "argv": ["python3", "scripts/llm_review_gate.py"]},
        "smoke": {"kind": "argv", "argv": ["true"]},
    }
    sessions = [{
        "id": "s01", "title": "Non-isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "verify": {"gates": ["adversarial-review", "llm-review-medium", "smoke"], "on_fail": "rework", "max_rework": 3},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    (root / "src" / "app.py").write_text("VALUE = 99\n")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    ab.apply_mutation(plan_dir / "PLAN.html", "it-1", status="DONE", note="applied")
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })

    # 1. Preflight fails on pass 1 -> vq.directive() MUST NOT be called for adversarial-review.
    directive_calls: list[str] = []
    real_directive = vq.directive

    def spy_directive(pd, sid, g):
        directive_calls.append(g["name"])
        return real_directive(pd, sid, g)

    monkeypatch.setattr(vq, "directive", spy_directive)
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("check_file_sizes", True, "BLOCK src/app.py exceeds 500 LOC"),
    )

    out1 = vfy.verify_begin(plan_dir, "s01")
    assert out1["action"] == "rework"
    assert out1["check_id"] == "check_file_sizes"
    assert directive_calls == [], "vq.directive must NOT dispatch any review gate when preflight fails"
    assert _statuses(plan_dir)["s01"] == "PARTIAL"
    assert _statuses(plan_dir)["it-1"] != "DONE"

    # 2. Fresh closeout -> preflight passes -> adversarial-review dispatched, then FAILS -> rework (round 2).
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {"s01": "fixed"}, "human_checkpoint_reason": None,
    })
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_pass())
    out2 = vfy.verify_begin(plan_dir, "s01")
    assert out2["action"] == "invoke-skill"
    assert out2["gate"] == "gate:adversarial-review"
    assert directive_calls == ["gate:adversarial-review"]

    # Record adversarial-review failure -> rework (rework_count becomes 2).
    rec_out = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "failed", note="blocking finding")
    assert rec_out["action"] == "rework"

    # 3. Review-first rework round (pass 3): introduce new repairable failure ->
    #    preflight MUST re-run BEFORE vq.directive() dispatches the review-first gate!
    directive_calls.clear()
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {"s01": "rework 2"}, "human_checkpoint_reason": None,
    })
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("check_types", True, "src/app.py:1: error: incompatible type"),
    )
    out3 = vfy.verify_begin(plan_dir, "s01")
    assert out3["action"] == "rework"
    assert out3["check_id"] == "check_types"
    assert directive_calls == [], "review-first rework round must run preflight before dispatching review"

    # 4. Direct verify_run_argv when preflight_passed is unset -> preflight runs AHEAD of verify_pass.run_argv!
    argv_calls: list[str] = []
    monkeypatch.setattr(vfy, "run_argv", lambda *a, **kw: (argv_calls.append("called"), {"returncode": 0, "stdout": "", "stderr": ""})[1])
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    st["outcome"] = None
    st.pop("preflight_passed", None)
    st["rework_count"] = 0  # reset budget so we test argv preflight cleanly
    vpaths._save_state(plan_dir, "s01", st)
    out4 = vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium")
    assert out4["action"] == "rework"
    assert out4["check_id"] == "check_types"
    assert argv_calls == [], "verify_pass.run_argv must NOT execute when preflight fails"


HARD_STOPS = (
    "gitleaks",
    "restricted_path",
    "merge_conflict",
    "index_lock",
    "missing_worktree",
    "missing_checker_or_tool_crash",
    "no_verify_refused",
    "missing_evidence",
    "unknown",
)


@pytest.mark.parametrize("hard_stop", HARD_STOPS)
@pytest.mark.parametrize("auto_mode", [False, True], ids=["manual", "auto"])
def test_hard_stop_matrix_halts_immediately_with_zero_rework(
    tmp_path: Path, hard_stop: str, auto_mode: bool,
) -> None:
    """Every non-repairable failure ALWAYS halts fail-closed immediately with zero rework."""
    gates = {"smoke": {"kind": "argv", "argv": ["true"]}}
    sessions = [{
        "id": "s01", "title": "Matrix", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "verify": {"gates": ["smoke"], "on_fail": "rework", "max_rework": 3},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    manifest = mio.load_manifest(plan_dir)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })
    args = SimpleNamespace(auto=True, auto_max_rework=3) if auto_mode else None
    if auto_mode:
        ap.set_auto_mode(plan_dir, True)
        ap.clock_start(plan_dir, "s01")

    res = crw.transition_commit_failure(
        plan_dir, manifest, "s01",
        check_id=hard_stop,
        repairable=False,
        excerpt=f"simulated {hard_stop} failure",
        worktree_path=root,
        source="member_preflight",
        args=args,
    )
    assert res["action"] == "halted"
    assert res["check_id"] == hard_stop
    assert res["repairable"] is False
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    assert st["rework_count"] == 0, f"{hard_stop} must NEVER consume rework"
    assert st["outcome"] == "halted"
    assert _statuses(plan_dir)["s01"] == "BLOCKED"
    assert _statuses(plan_dir)["it-1"] != "DONE"
    assert (rsi.load_state(plan_dir).get("halt") or {}).get("set") is True
    ev_names = [e.get("event") for e in _events(plan_dir)]
    assert "worktree_commit_halted" in ev_names
    assert "worktree_commit_rework" not in ev_names


@pytest.mark.parametrize("check_id", ["ruff", "check_file_sizes", "check_types", "doc_check", "verify-routing"])
def test_repairable_checks_rework_and_on_fail_halt_stops_immediately(tmp_path: Path, check_id: str) -> None:
    """Repairable checks transition to bounded rework when on_fail=rework, and halt with zero rework when on_fail=halt."""
    gates = {"smoke": {"kind": "argv", "argv": ["true"]}}
    sessions = [
        {"id": "s01", "title": "Reworkable", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
         "verify": {"gates": ["smoke"], "on_fail": "rework", "max_rework": 2}},
        {"id": "s02", "title": "Halt-only", "items": ["it-2"], "model": "Sonnet", "prompt": "do it",
         "verify": {"gates": ["smoke"], "on_fail": "halt", "max_rework": 2}},
    ]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    manifest = mio.load_manifest(plan_dir)
    for sid, iid in (("s01", "it-1"), ("s02", "it-2")):
        ab.apply_mutation(plan_dir / "PLAN.html", sid, status="DOING", note=None)
        cp.persist(plan_dir, sid, {
            "session": sid, "result": "DONE", "items_completed": [iid],
            "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
        })

    r1 = crw.transition_commit_failure(
        plan_dir, manifest, "s01", check_id=check_id, repairable=True,
        excerpt=f"{check_id} violation", worktree_path=root,
    )
    assert r1["action"] == "rework"
    assert r1["attempt"] == 1
    assert ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))["rework_count"] == 1

    r2 = crw.transition_commit_failure(
        plan_dir, manifest, "s02", check_id=check_id, repairable=True,
        excerpt=f"{check_id} violation", worktree_path=root,
    )
    assert r2["action"] == "halted"
    assert ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s02"))["rework_count"] == 0


def test_clean_repo_preflight_skips_state_write_and_avoids_bak_file(tmp_path: Path) -> None:
    """When the repo has zero changed paths, non_isolated_preflight must not rewrite
    _verify_state/<sid>.json (which would create an untracked .bak file before run_argv)."""
    gates = {"smoke": {"kind": "argv", "argv": ["true"]}}
    sessions = [{
        "id": "s01", "title": "Clean", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "verify": {"gates": ["smoke"], "on_fail": "rework", "max_rework": 1},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    wt.git(["add", "-A"], root, check=True)
    wt.git(["commit", "-q", "-m", "commit fixture config"], root, check=True)
    manifest = mio.load_manifest(plan_dir)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })
    state_file = vpaths.verify_state_path(plan_dir, "s01")
    bak_file = Path(f"{state_file}.bak")
    state = {"session_id": "s01", "gate_status": {"gate:smoke": "pending"}, "outcome": None, "rework_count": 0}
    vpaths._save_state(plan_dir, "s01", state)
    assert not bak_file.exists()

    res = crw.non_isolated_preflight(plan_dir, manifest, "s01", state)
    assert res is None
    assert "preflight_passed" not in state
    assert not bak_file.exists()


def test_isolated_member_missing_record_and_mixed_blocked_closeout_require_preflight(
    tmp_path: Path, monkeypatch,
) -> None:
    """Negative regression (Finding 2): isolated members lacking a worktree record
    MUST halt, and mixed BLOCKED closeouts carrying items_completed MUST pass
    preflight before any item is marked DONE."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    sessions = [{
        "id": "s01", "title": "Isolated Member", "items": ["it-1", "it-2"], "model": "Sonnet",
        "prompt": "do it",
        "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions)
    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))

    # Part A: missing worktree record halts fail-closed without marking it-1 DONE.
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    co_done = _write_closeout_file(tmp_path, "co_missing.txt", "s01", ["it-1", "it-2"])
    with pytest.raises(SystemExit) as exc1:
        runner.cmd_apply(plan_dir, "s01", co_done)
    assert exc1.value.code == 1
    assert captured[-1]["action"] == "halted"
    assert captured[-1]["check_id"] == "missing_worktree"
    assert _statuses(plan_dir)["it-1"] != "DONE"
    assert _statuses(plan_dir)["it-2"] != "DONE"

    # Part B: mixed BLOCKED closeout with items_completed=["it-1"] runs preflight
    # and halts on failure before marking it-1 DONE.
    manifest = mio.load_manifest(plan_dir)
    paths = wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)
    member_dir = Path(paths["s01"])
    (member_dir / "src" / "app.py").write_text("VALUE = 5\n")
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("gitleaks", False, "gitleaks found secret-shaped content"),
    )
    co_mixed = tmp_path / "co_mixed.txt"
    co_mixed.write_text(
        "<plan-execute-closeout>\n"
        + json.dumps({
            "session": "s01", "result": "BLOCKED", "items_completed": ["it-1"],
            "items_blocked": ["it-2"], "notes": {"it-1": "done", "it-2": "blocked", "s01": "mixed"},
            "dispatch_next": False, "human_checkpoint_reason": "need input",
            "decision_brief": {
                "attempts": ["tried"], "findings": [{"source": "local", "takeaway": "blocked"}],
                "options": ["a"], "recommendation": "a", "owner_call": "taste",
            },
        })
        + "\n</plan-execute-closeout>\n"
    )
    with pytest.raises(SystemExit) as exc2:
        runner.cmd_apply(plan_dir, "s01", co_mixed)
    assert exc2.value.code == 1
    assert captured[-1]["action"] == "halted"
    assert captured[-1]["check_id"] == "gitleaks"
    assert _statuses(plan_dir)["it-1"] != "DONE"


@pytest.mark.parametrize(
    ("rc", "err_text"),
    [(128, "fatal: bad git metadata"), (127, "git: command not found")],
    ids=["exit128", "git-missing"],
)
def test_git_discovery_failure_halts_review_preflight_instead_of_bypassing(
    tmp_path: Path, monkeypatch, rc: int, err_text: str,
) -> None:
    """Negative regression (Finding 3): broken Git metadata or missing git must route
    through the hard-stop transition and NEVER dispatch a review skill."""
    gates = {"adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": ""}}
    sessions = [{
        "id": "s01", "title": "Non-isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "verify": {"gates": ["adversarial-review"], "on_fail": "rework", "max_rework": 2},
    }]
    _, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })
    directive_calls: list[str] = []
    monkeypatch.setattr(vq, "directive", lambda pd, sid, g: (directive_calls.append(g["name"]), {"action": "invoke-skill"})[1])
    real_git = wt.git

    def failing_rev_parse(args, cwd, **kw):
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return rc, "", err_text
        return real_git(args, cwd, **kw)

    monkeypatch.setattr(wt, "git", failing_rev_parse)
    out = vfy.verify_begin(plan_dir, "s01")
    assert out["action"] == "halted"
    assert out["repairable"] is False
    assert directive_calls == [], "git discovery failure must never dispatch review skills"


def test_restart_resume_cannot_bypass_halted_isolated_member_until_fresh_apply(
    tmp_path: Path, monkeypatch,
) -> None:
    """Negative regression (Finding 4): --resume and _advance must reject a halted
    isolated member until a fresh apply records successful preflight and commit."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    gates = {"adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": ""}}
    sessions = [{
        "id": "s01", "title": "Isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
        "verify": {"gates": ["adversarial-review"], "on_fail": "rework", "max_rework": 2},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    manifest = mio.load_manifest(plan_dir)
    paths = wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)
    member_dir = Path(paths["s01"])
    (member_dir / "src" / "app.py").write_text("VALUE = 11\n")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })

    # Trigger hard stop on isolated member.
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("gitleaks", False, "gitleaks found secret-shaped content"),
    )
    res_halt = crw.member_preflight_and_commit(
        plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE",
    )
    assert res_halt["status"] == "halted"

    # Restart/resume, dry-run query, and direct _advance MUST all reject verification.
    assert vfy.verify_begin(plan_dir, "s01", resume=True)["action"] == "halted"
    assert vfy.verify_begin(plan_dir, "s01", dry_run=True, resume=True)["action"] == "halted"
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    computed = vfy.compute_gates(plan_dir, manifest, "s01")
    assert vfy._advance(plan_dir, "s01", computed, st, False)["action"] == "halted"

    # Fresh apply with passing preflight & commit unlocks verification.
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_pass())
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {"s01": "clean retry"}, "human_checkpoint_reason": None,
    })
    res_ok = crw.member_preflight_and_commit(
        plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE",
    )
    assert res_ok["status"] == "committed"
    out_next = vfy.verify_begin(plan_dir, "s01")
    assert out_next["action"] == "invoke-skill"
    assert out_next["gate"] == "gate:adversarial-review"


@pytest.mark.parametrize("auto_mode", [False, True], ids=["manual", "auto"])
def test_formatter_retry_success_preserves_attempt1_stdout_and_stderr(
    tmp_path: Path, auto_mode: bool,
) -> None:
    """Negative regression (Finding 1): when a formatter retry succeeds, attempt-1
    stdout and stderr MUST be preserved (never discarded)."""
    import auto_hygiene as ah  # noqa: PLC0415

    sessions = [{"id": "s01", "title": "Fmt", "items": ["it-1"], "model": "Sonnet", "prompt": "do it"}]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions)
    if auto_mode:
        ap.set_auto_mode(plan_dir, True)
        ap.clock_start(plan_dir, "s01")
    marker = tmp_path / f"fmt-once-{auto_mode}"
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        f'if [ ! -f "{marker}" ]; then\n'
        f'  touch "{marker}"\n'
        '  printf "VALUE = 42\\n" > src/app.py\n'
        '  echo "ruff format: reformatted src/app.py" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    hook.chmod(0o755)
    (root / "src" / "app.py").write_text("VALUE=42\n")
    wt.git(["add", "src/app.py"], root, check=True)

    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "fmt retry"], plan_dir, "s01", auto_mode=auto_mode, slug="fixture",
    )
    assert rc == 0, (out, err)
    assert "fmt retry" in out
    assert "ruff format: reformatted src/app.py" in err
    if auto_mode:
        evs = [e for e in _events(plan_dir) if e.get("event") == "commit_hook_autofix_retry"]
        assert len(evs) == 1
        assert "ruff format: reformatted src/app.py" in evs[0]["attempt1_stderr"]
        assert "attempt1_stdout" in evs[0]


def test_halted_isolated_member_with_empty_changes_cannot_clear_halt_or_claim_committed(
    tmp_path: Path, monkeypatch,
) -> None:
    """Negative regression (Findings 2 & 4): a halted isolated member with empty
    changed_paths and no commit MUST stay halted and never return status=committed."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    gates = {"adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": ""}}
    sessions = [{
        "id": "s01", "title": "Isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
        "verify": {"gates": ["adversarial-review"], "on_fail": "rework", "max_rework": 2},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    manifest = mio.load_manifest(plan_dir)
    paths = wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)
    member_dir = Path(paths["s01"])
    (member_dir / "src" / "app.py").write_text("VALUE = 13\n")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    cp.persist(plan_dir, "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["it-1"],
        "items_blocked": [], "notes": {}, "human_checkpoint_reason": None,
    })

    # Halt the member on a hard stop.
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("gitleaks", False, "gitleaks found secret-shaped content"),
    )
    res_halt = crw.member_preflight_and_commit(
        plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE", items_completed=["it-1"],
    )
    assert res_halt["status"] == "halted"

    # Revert the worktree so changed_paths is empty and no commit would happen.
    wt.git(["checkout", "--", "src/app.py"], member_dir, check=True)
    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))

    co_clean = _write_closeout_file(tmp_path, "co_clean.txt", "s01", ["it-1"])
    with pytest.raises(SystemExit) as exc_info:
        runner.cmd_apply(plan_dir, "s01", co_clean)
    assert exc_info.value.code == 1
    assert captured[-1]["action"] == "halted"
    assert _statuses(plan_dir)["it-1"] != "DONE"
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    assert st["commit_preflight_halted"] is True
    assert st["outcome"] == "halted"


def test_non_isolated_session_recovers_from_commit_hard_stop_after_fresh_apply(
    tmp_path: Path, monkeypatch,
) -> None:
    """Negative regression (New HIGH): a non-isolated session halted on a commit
    hard stop MUST remain blocked on --resume/stale closeout, stay halted if a
    fresh apply still fails preflight, and recover cleanly once a fresh apply
    passes non_isolated_preflight."""
    gates = {"adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": ""}}
    sessions = [{
        "id": "s01", "title": "Non-isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "verify": {"gates": ["adversarial-review"], "on_fail": "rework", "max_rework": 2},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions, gates=gates)
    (root / "src" / "app.py").write_text("VALUE = 77\n")
    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))

    # 1. First apply + verify_begin hits hard stop (gitleaks).
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    co1 = _write_closeout_file(tmp_path, "co1.txt", "s01", ["it-1"])
    runner.cmd_apply(plan_dir, "s01", co1)
    monkeypatch.setattr(
        cpf, "run_staged_preflight",
        lambda *a, **kw: _pf_fail("gitleaks", False, "gitleaks found secret-shaped content"),
    )
    out_halt = vfy.verify_begin(plan_dir, "s01")
    assert out_halt["action"] == "halted"
    assert vfy.verify_begin(plan_dir, "s01", resume=True)["action"] == "halted"

    # 2. Fresh apply while preflight STILL fails -> remains halted, item stays non-DONE.
    co2 = _write_closeout_file(tmp_path, "co2.txt", "s01", ["it-1"])
    with pytest.raises(SystemExit) as exc_still:
        runner.cmd_apply(plan_dir, "s01", co2)
    assert exc_still.value.code == 1
    assert captured[-1]["action"] == "halted"
    assert _statuses(plan_dir)["it-1"] != "DONE"

    # 3. Fix repo + fresh apply with passing preflight -> clears halt and unlocks verify_begin.
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_pass())
    co3 = _write_closeout_file(tmp_path, "co3.txt", "s01", ["it-1"])
    runner.cmd_apply(plan_dir, "s01", co3)
    assert captured[-1]["applied"] is True
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))
    assert st["commit_preflight_halted"] is False
    out_next = vfy.verify_begin(plan_dir, "s01")
    assert out_next["action"] == "invoke-skill"
    assert out_next["gate"] == "gate:adversarial-review"


def test_isolated_member_halt_and_noop_require_real_commit(tmp_path: Path, monkeypatch) -> None:
    """Negative regression: halted isolated member keeps halt on sha=None; clean member refuses noop."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    sessions = [{
        "id": "s01", "title": "Isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
        "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions)
    manifest = mio.load_manifest(plan_dir)
    member_dir = Path(wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)["s01"])
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)
    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured: list[dict] = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))

    co1 = _write_closeout_file(tmp_path, "co_noop.txt", "s01", ["it-1"])
    with pytest.raises(SystemExit) as exc_noop:
        runner.cmd_apply(plan_dir, "s01", co1)
    assert exc_noop.value.code == 1 and captured[-1]["check_id"] == "missing_evidence"
    assert _statuses(plan_dir)["it-1"] != "DONE"

    (member_dir / "src" / "app.py").write_text("VALUE = 99\n")
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_pass())
    monkeypatch.setattr(wt, "commit_member", lambda *a, **kw: None)
    co2 = _write_closeout_file(tmp_path, "co_nosha.txt", "s01", ["it-1"])
    with pytest.raises(SystemExit) as exc_nosha:
        runner.cmd_apply(plan_dir, "s01", co2)
    assert exc_nosha.value.code == 1 and captured[-1]["action"] == "halted"
    assert ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))["commit_preflight_halted"] is True


def test_non_isolated_halt_recovery_refuses_none_repo_or_empty_checked_paths(
    tmp_path: Path, monkeypatch,
) -> None:
    """Negative regression: recovery must not clear halt when repo is None or checked_paths is empty."""
    sessions = [{
        "id": "s01", "title": "Non-isolated", "items": ["it-1"], "model": "Sonnet", "prompt": "do it",
    }]
    root, plan_dir = _build_fixture_plan(tmp_path, sessions)
    manifest = mio.load_manifest(plan_dir)
    (root / "src" / "app.py").write_text("VALUE = 55\n")
    co = {"session": "s01", "result": "DONE", "items_completed": ["it-1"], "items_blocked": [], "notes": {}, "human_checkpoint_reason": None}
    cp.persist(plan_dir, "s01", co)
    crw.transition_commit_failure(plan_dir, manifest, "s01", check_id="gitleaks", repairable=False, excerpt="secret", worktree_path=root, source="verify_preflight")
    cp.persist(plan_dir, "s01", co)
    st = ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))

    monkeypatch.setattr(crw, "_resolve_repo_for_preflight", lambda *a, **kw: (None, None))
    res_norepo = crw.non_isolated_preflight(plan_dir, manifest, "s01", st, allow_halt_recovery=True)
    assert res_norepo is not None and res_norepo["action"] == "halted"
    assert ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))["commit_preflight_halted"] is True

    monkeypatch.setattr(crw, "_resolve_repo_for_preflight", lambda *a, **kw: (root, None))
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: {**_pf_pass(), "checked_paths": []})
    res_empty = crw.non_isolated_preflight(plan_dir, manifest, "s01", st, allow_halt_recovery=True)
    assert res_empty is not None and res_empty["action"] == "halted"
    assert ssio.read_json_with_bak(vpaths.verify_state_path(plan_dir, "s01"))["commit_preflight_halted"] is True


def test_resolve_repo_accepts_mount_boundary_non_git_and_refuses_corrupt_git(tmp_path: Path, monkeypatch) -> None:
    """Mount-boundary non-git stderr (Linux/EC2 /tmp) is benign; broken .git pointers still fail closed."""
    plan_dir = tmp_path / "proj" / "_plans" / "p"
    plan_dir.mkdir(parents=True)
    mount_err = "fatal: not a git repository (or any parent up to mount point /tmp)\nStopping at filesystem boundary"
    monkeypatch.setattr(wt, "git", lambda *a, **kw: (128, "", mount_err))
    assert crw._resolve_repo_for_preflight(plan_dir, tmp_path / "proj") == (None, None)
    monkeypatch.setattr(wt, "git", lambda *a, **kw: (128, "", "fatal: not a git repository: '/bad/.git'"))
    repo, err = crw._resolve_repo_for_preflight(plan_dir, tmp_path / "proj")
    assert repo is None and err is not None and "not a git repository" in err
