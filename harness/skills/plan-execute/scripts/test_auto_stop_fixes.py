"""Targeted regression tests for the 4 `--auto` false-stop fixes."""

from __future__ import annotations

from pathlib import Path
import subprocess

import auto_land_test_guard as altg
import auto_policy as ap
import auto_policy_paths as app
from test_auto_policy import _init_repo


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_rail2_split_allows_review_elevated_and_blocks_secrets_and_settings(tmp_path: Path) -> None:
    root = _init_repo(tmp_path, "rail2_split")
    for allowed in (".github/workflows/ci.yml", "hooks/dispatch.py", "githooks/pre-commit",
                    "scripts/gearbox", "model-routing.yaml"):
        assert app.is_restricted_or_secret_path([allowed], root) is False, allowed
    for blocked in (".env", "certs/a.pem", "settings.json", "settings.local.json",
                    ".claude/settings.json", ".claude/settings.local.json", ".claude/sensitive-paths.txt"):
        assert app.is_restricted_or_secret_path([blocked], root) is True, blocked


def test_plan_wall_budget_scales_with_total_sessions() -> None:
    assert ap.CircuitBreakerConfig().plan_wall_min == 600.0
    assert ap.CircuitBreakerConfig(total_sessions=4).plan_wall_min == 600.0
    assert ap.CircuitBreakerConfig(total_sessions=17).plan_wall_min == 1530.0
    assert ap.CircuitBreakerConfig(total_sessions=20, plan_wall_min=120.0).plan_wall_min == 120.0


def test_planned_test_edit_allowed_when_declared_and_still_blocks_skip_or_drop(tmp_path: Path) -> None:
    root = _init_repo(tmp_path, "planned_tests")
    test_file = root / "tests" / "test_demo.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 2 == 2\n")
    _git(root, "add", "tests/test_demo.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    base_sha = _git(root, "rev-parse", "HEAD")

    # 1. Modifying an existing test assertion: refused when undeclared, allowed when declared.
    test_file.write_text("def test_one():\n    assert 1 + 1 == 2\n\ndef test_two():\n    assert 2 == 2\n")
    _git(root, "add", "tests/test_demo.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "edit")
    edit_sha = _git(root, "rev-parse", "HEAD")
    assert altg._check_test_diff(root, base_sha, edit_sha, "slug") is not None
    assert altg._check_test_diff(root, base_sha, edit_sha, "slug", declared_paths={"tests/test_demo.py"}) is None

    # 2. Deleting a test function is STILL refused even when declared.
    test_file.write_text("def test_one():\n    assert 1 + 1 == 2\n")
    _git(root, "add", "tests/test_demo.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "drop")
    drop_sha = _git(root, "rev-parse", "HEAD")
    err_drop = altg._check_test_diff(root, base_sha, drop_sha, "slug", declared_paths={"tests/test_demo.py"})
    assert err_drop is not None and "reduces test function count" in err_drop

    # 3. Adding pytest.mark.skip is STILL refused even when declared.
    test_file.write_text("import pytest\n\n@pytest.mark.skip\ndef test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 2 == 2\n")
    _git(root, "add", "tests/test_demo.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "skip")
    skip_sha = _git(root, "rev-parse", "HEAD")
    err_skip = altg._check_test_diff(root, base_sha, skip_sha, "slug", declared_paths={"tests/test_demo.py"})
    assert err_skip is not None and "skip" in err_skip.lower()


def test_cross_family_dissent_allows_non_security_high_only_when_allowed() -> None:
    rule = "1. Output is wrong. 2. A secret leaks."
    high_finding = [
        {"kind": "finding", "fid": "f1", "file": "src/a.py", "line": 10, "severity": "high",
         "summary": "edge case on empty list", "status": "open", "rule": 1, "attempt": 1},
    ]
    crit_finding = [
        {"kind": "finding", "fid": "f2", "file": "src/a.py", "line": 10, "severity": "critical",
         "summary": "edge case on empty list", "status": "open", "rule": 1, "attempt": 1},
    ]
    sec_finding = [
        {"kind": "finding", "fid": "f3", "file": "src/a.py", "line": 10, "severity": "high",
         "summary": "auth bypass on header", "status": "open", "rule": 1, "attempt": 1},
    ]
    # Single-reviewer gate: HIGH still refused.
    assert ap.accept_open_eligibility({"gate:llm-review-medium": high_finding}, rule, set())["eligible"] is False
    # Cross-family dissent (allow_high_gates): non-security HIGH is eligible.
    ok = ap.accept_open_eligibility(
        {"gate:cross-family-review-medium": high_finding}, rule, set(),
        allow_high_gates={"gate:cross-family-review-medium"},
    )
    assert ok["eligible"] is True and ok["findings"][0]["severity"] == "high"
    # CRITICAL and security HIGH remain refused even with allow_high_gates.
    assert ap.accept_open_eligibility(
        {"gate:cross-family-review-medium": crit_finding}, rule, set(),
        allow_high_gates={"gate:cross-family-review-medium"},
    )["eligible"] is False
    assert ap.accept_open_eligibility(
        {"gate:cross-family-review-medium": sec_finding}, rule, set(),
        allow_high_gates={"gate:cross-family-review-medium"},
    )["eligible"] is False


def test_helper_contextmanager_allowed_in_test_file_but_blocked_on_test_fn(tmp_path: Path) -> None:
    root = _init_repo(tmp_path, "ast_helper_dec")
    helper = root / "tests" / "answer_cost.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("x = 1\n")
    _git(root, "add", "tests/answer_cost.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    base_sha = _git(root, "rev-parse", "HEAD")

    # Helper function with @contextlib.contextmanager and helper @dataclass are allowed.
    helper.write_text(
        "import contextlib\nimport dataclasses\n\n"
        "@dataclasses.dataclass\nclass _Row:\n    val: int\n\n"
        "@contextlib.contextmanager\ndef _exact_usd_ctx():\n    yield\n\n"
        "def test_ok():\n    with _exact_usd_ctx():\n        assert _Row(1).val == 1\n"
    )
    _git(root, "add", "tests/answer_cost.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "helper")
    ok_sha = _git(root, "rev-parse", "HEAD")
    assert altg._check_test_diff(root, base_sha, ok_sha, "slug", declared_paths={"tests/answer_cost.py"}) is None

    # Applying @contextlib.contextmanager to a test_* function itself stays refused (would skip execution).
    helper.write_text(
        "import contextlib\n\n@contextlib.contextmanager\ndef test_sneaky():\n    yield\n"
    )
    _git(root, "add", "tests/answer_cost.py")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "sneaky")
    bad_sha = _git(root, "rev-parse", "HEAD")
    err = altg._check_test_diff(root, base_sha, bad_sha, "slug", declared_paths={"tests/answer_cost.py"})
    assert err is not None and "disallowed decorator" in err


def test_mark_done_and_release_pause_active_clock(tmp_path: Path) -> None:
    import json
    import article_block as ab
    import mark_done as mkd
    import run
    from test_verify import make_plan

    root = tmp_path / "md_clk"
    root.mkdir()
    plan_dir = make_plan(root, [
        {"id": "s01", "title": "One", "items": ["it-1"], "model": "Sonnet", "prompt": "do one"},
        {"id": "s02", "title": "Two", "items": ["it-2"], "model": "Sonnet", "prompt": "do two"},
    ], gates={})
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING")
    ab.apply_mutation(plan_dir / "PLAN.html", "s02", status="DOING")
    ap.set_auto_mode(plan_dir, True)
    ap.clock_start(plan_dir, "s01", now=1000.0)
    ap.clock_start(plan_dir, "s02", now=1000.0)

    res = mkd.mark_done(str(plan_dir), "s01", "abcdef1", note="done by hand")
    assert res["marked"] is True
    clk = json.loads((plan_dir / "_auto_clock.json").read_text())
    assert clk["sessions"]["s01"]["intervals"][-1][1] is not None
    assert clk["sessions"]["s02"]["intervals"][-1][1] is None

    run.cmd_release(str(plan_dir))
    clk2 = json.loads((plan_dir / "_auto_clock.json").read_text())
    assert clk2["paused"] is True
    assert clk2["sessions"]["s02"]["intervals"][-1][1] is not None


def test_verify_indeterminate_pauses_active_clock(tmp_path: Path, monkeypatch) -> None:
    import json
    import time
    import article_block as ab
    import verify as vfy
    from test_verify import make_plan

    root = tmp_path / "ind_clk"
    root.mkdir()
    plan_dir = make_plan(root, [
        {"id": "s01", "title": "One", "items": ["it-1"], "model": "Sonnet", "prompt": "do one"},
    ], gates={})
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING")
    (plan_dir / "_verify_state").mkdir(exist_ok=True)
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps({
        "session_id": "s01", "gates": ["gate:llm-review-medium"],
        "gate_status": {"gate:llm-review-medium": "pending"}, "outcome": None,
        "rework_count": 0, "max_rework": 4, "failures": {},
    }))
    gate_def = {"name": "gate:llm-review-medium", "kind": "argv", "argv": ["true"], "indeterminate_exit": 2}
    monkeypatch.setattr(vfy, "compute_gates", lambda *a, **k: [gate_def])
    monkeypatch.setattr(vfy, "run_argv", lambda *a, **k: {"returncode": 2, "stdout": "", "stderr": "quota limit"})
    ap.set_auto_mode(plan_dir, True)
    ap.clock_start(plan_dir, "s01", now=time.time() - 10.0)

    out = vfy._run_gate(str(plan_dir), "s01", "gate:llm-review-medium")
    assert out["action"] == "indeterminate"
    clk = json.loads((plan_dir / "_auto_clock.json").read_text())
    assert clk["sessions"]["s01"]["intervals"][-1][1] is not None


def test_no_auto_land_preserves_auto_mode_for_land_repair_while_no_auto_disables(tmp_path: Path) -> None:
    from types import SimpleNamespace
    import auto_land as al

    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)

    ns_land = SimpleNamespace(
        auto=False, no_auto=False, no_auto_land=True,
        auto_max_rework=None, auto_session_budget_min=None, auto_plan_budget_min=None,
    )
    assert al.apply_no_auto_land(plan_dir, None, None, ns_land) is True
    assert al.is_auto_active(plan_dir) is False
    assert ap.get_auto_mode(plan_dir) is True
    assert al.is_auto_repair_authorized(plan_dir) is True

    ns_off = SimpleNamespace(
        auto=False, no_auto=True, no_auto_land=False,
        auto_max_rework=None, auto_session_budget_min=None, auto_plan_budget_min=None,
    )
    assert al.apply_no_auto_land(plan_dir, None, None, ns_off) is True
    assert ap.get_auto_mode(plan_dir) is False
    assert al.is_auto_repair_authorized(plan_dir) is False


def test_scan_manifest_rails_allows_answered_done_pre_dispatch_checkpoint_only(tmp_path: Path) -> None:
    import json
    import article_block as ab
    import auto_land_guards as alg
    from test_verify import make_plan

    root = tmp_path / "chk_rail"
    root.mkdir()
    plan_dir = make_plan(root, [
        {"id": "s01", "title": "Checkpoint session", "items": ["it-1"], "model": "Sonnet", "prompt": "do one"},
    ], gates={})
    base_manifest = json.loads((plan_dir / "manifest.json").read_text())
    base_manifest["sessions"][0]["guards_irreversible"] = True
    base_manifest["sessions"][0].setdefault("dispatch", {})["requires_human_checkpoint"] = True
    (plan_dir / "manifest.json").write_text(json.dumps(base_manifest))
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DONE")

    # 1. No answer recorded -> still parks.
    hit = alg._scan_manifest_rails(plan_dir)
    assert hit is not None and hit[0] == "auto-land-rail-blocked"

    # 2. --no-answer (given=False) -> still parks.
    ts = "2026-12-16T10:00:00+00:00"
    (plan_dir / "run.ndjson").write_text(json.dumps({
        "ts": ts, "event": "checkpoint_reached", "kind": "pre_dispatch", "session_ids": ["s01"],
    }) + "\n")
    (plan_dir / "_checkpoint_answers.ndjson").write_text(json.dumps({
        "at": "2026-12-16T10:05:00+00:00", "session": "s01", "answers_checkpoint": ts, "given": False, "answer": "",
    }) + "\n")
    assert alg._scan_manifest_rails(plan_dir) is not None

    # 3. Valid non-empty owner answer + DONE -> passes pre-publish manifest rail scan.
    (plan_dir / "_checkpoint_answers.ndjson").write_text(json.dumps({
        "at": "2026-12-16T10:05:00+00:00", "session": "s01", "answers_checkpoint": ts,
        "given": True, "answer": "Option 1 approved",
    }) + "\n")
    assert alg._scan_manifest_rails(plan_dir) is None

    # 4. Not DONE -> still parks even with answer.
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING")
    assert alg._scan_manifest_rails(plan_dir) is not None

    # 5. Manifest-level guards_irreversible or session prod_deploy ALWAYS block even when s01 is answered & DONE.
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DONE")
    m_prod = json.loads(json.dumps(base_manifest))
    m_prod["sessions"][0]["prod_deploy"] = True
    (plan_dir / "manifest.json").write_text(json.dumps(m_prod))
    hit_prod = alg._scan_manifest_rails(plan_dir)
    assert hit_prod is not None and hit_prod[0] == "auto-land-rail-blocked"

    m_top = {**base_manifest, "guards_irreversible": True}
    (plan_dir / "manifest.json").write_text(json.dumps(m_top))
    hit_top = alg._scan_manifest_rails(plan_dir)
    assert hit_top is not None and hit_top[0] == "auto-land-rail-blocked"


def test_auto_land_py_ast_allows_strict_planted_marker_and_refuses_abuses() -> None:
    import auto_land_py_ast as alpa

    clean_new = (
        "import pytest\n"
        '@pytest.mark.planted("scripts/mod.py", "if ok:", "if False:")\n'
        "def test_ok():\n"
        "    assert True\n"
    )
    assert alpa.check_py_test_file("", clean_new, "scripts/test_new.py") is None

    old_existing = "import pytest\ndef test_old():\n    assert True\n"
    added_existing = (
        old_existing
        + '@pytest.mark.planted("scripts/mod.py", "if ok:", "if False:")\n'
        + "def test_added():\n    assert True\n"
    )
    assert alpa.check_py_test_file(old_existing, added_existing, "scripts/test_old.py") is None

    for bad_dec in (
        '@pytest.mark.planted(call_fn(), "old", "new")',
        '@pytest.mark.planted("scripts/mod.py", "old")',
        '@pytest.mark.planted("scripts/mod.py", "old", "new", reason="x")',
        '@pytest.mark.planted("scripts/mod.py", "__test__", "x")',
        '@pytest.mark.skip(reason="nope")',
        '@pytest.mark.xfail(reason="nope")',
    ):
        body = f"import pytest\n{bad_dec}\ndef test_bad():\n    assert True\n"
        assert alpa.check_py_test_file("", body, "scripts/test_bad.py") is not None, bad_dec
