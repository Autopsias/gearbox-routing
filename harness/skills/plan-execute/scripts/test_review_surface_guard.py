"""Tests for ``review_surface_guard`` and its ``invoke-skill`` directive warning.

    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 scripts/pytest-m -q skills/plan-execute/scripts/test_review_surface_guard.py
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parents[2]
sys.path.insert(0, str(SCRIPTS))

import land_gate_parallel as lgp  # noqa: E402
import review_surface_guard as rsg  # noqa: E402
from worktree import git  # noqa: E402

FIXTURE_PREFIX = "skills/repo-health/scripts/proof_fixtures/"


def test_uncovered_flags_data_extensions_anywhere_and_leaves_code():
    surface = [
        "src/app.py",
        "README.md",
        "config.json",
        "data/out.xml",
        "notes.txt",
        "runs/code.exit",
        "metrics/table.csv",
        "events/run.ndjson",
        "logs/build.log",
        "tests/ui.snap",
        "upper/REPORT.XML",
    ]
    before = list(surface)
    hits = rsg.uncovered(surface, [])
    assert surface == before
    assert hits == [
        "data/out.xml",
        "notes.txt",
        "runs/code.exit",
        "metrics/table.csv",
        "events/run.ndjson",
        "logs/build.log",
        "tests/ui.snap",
        "upper/REPORT.XML",
    ]


def test_uncovered_flags_every_file_under_fixtures_or_proof_fixtures():
    surface = [
        "fixtures/sample.py",
        "pkg/fixtures/nested/schema.json",
        "skills/repo-health/scripts/proof_fixtures/helper.py",
        "src/fixtures.py",
        "src/my_fixtures/helper.py",
        "src/fixtures_v2/helper.py",
    ]
    hits = rsg.uncovered(surface, [])
    assert hits == [
        "fixtures/sample.py",
        "pkg/fixtures/nested/schema.json",
        "skills/repo-health/scripts/proof_fixtures/helper.py",
    ]


def test_uncovered_respects_whole_component_base_excludes():
    surface = [
        "skills/x/a.txt",
        "skills/xy/a.txt",
        "./skills/x/sub/b.xml",
        "docs/exact.txt",
        "docs/exact.txt.log",
    ]
    excludes = ["# comment", "", "skills/x/", "docs/exact.txt"]
    assert rsg.uncovered(surface, excludes) == ["skills/xy/a.txt", "docs/exact.txt.log"]


def test_directive_payload_caps_paths_at_20_and_includes_fix():
    paths = [f"data/f{i:02d}.txt" for i in range(25)]
    payload = rsg.directive_payload(paths)
    assert payload["count"] == 25
    assert len(payload["paths"]) == 20
    assert payload["paths"] == paths[:20]
    assert ".review-exclude" in payload["fix"]
    assert "main" in payload["fix"]

    empty = rsg.directive_payload([])
    assert empty == {"count": 0, "paths": []}


def test_skill_directive_reports_uncovered_data_files_without_mutating_surface(tmp_path, monkeypatch):
    monkeypatch.setattr(lgp, "save", lambda *_a, **_kw: None)
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    g = {"skill": "adversarial-review", "args": "Review-only gate."}
    st = {"land_path": str(tmp_path), "skill_gates": {}}
    surface = [f"fixtures/case_{i:02d}.py" for i in range(23)] + ["src/main.py"]
    before = list(surface)

    rec, directive = lgp.skill_directive(
        str(tmp_path), {}, st, "adversarial-review", g, "m1:p1:c1:d1", len(surface),
        surface=surface, base_excludes=[],
    )
    assert rec is None
    assert surface == before
    assert directive["files_examined"] == 24
    warn = directive["uncovered_data_files"]
    assert warn["count"] == 23
    assert len(warn["paths"]) == 20
    assert warn["fix"] == rsg.FIX_HINT


def test_skill_directive_derives_surface_and_base_excludes_from_git(tmp_path, monkeypatch):
    from _land_fixture import build_repo, isolate, main_side, work

    fx = build_repo(tmp_path)
    main_side(fx, ".review-exclude", "excluded/\n")
    iso = isolate(fx, "plan-a")
    git(["pull", "-q", "--no-rebase", "--no-edit", "origin", "main"], iso["tree"], check=True)
    work(iso["tree"], "excluded/covered.xml", "<ok/>\n", msg="add covered xml")
    work(iso["tree"], "fixtures/uncovered.py", "X = 1\n", msg="add uncovered fixture")
    work(iso["tree"], "src/code.py", "Y = 2\n", msg="add code")
    base = git(["rev-parse", "origin/main"], iso["tree"], check=True)[1]

    monkeypatch.setattr(lgp, "save", lambda *_a, **_kw: None)
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    g = {"skill": "adversarial-review", "args": "Review-only gate."}
    st = {"land_path": iso["tree"], "expected": base, "skill_gates": {}}

    rec, directive = lgp.skill_directive(iso["plan_dir"], {"slug": "plan-a"}, st, "adversarial-review", g, "k1", 3)
    assert rec is None
    assert directive["uncovered_data_files"] == {
        "count": 1,
        "paths": ["fixtures/uncovered.py"],
        "fix": rsg.FIX_HINT,
    }


def test_fixture_replay_uses_base_excludes():
    """Replay merge 094fbb3a against base 5a7d91f8^ (before PR #402) and 5a7d91f8 (PR #402)."""
    rc, out, err = git(["diff", "--name-only", "094fbb3a^1", "094fbb3a"], str(REPO_ROOT))
    assert rc == 0, err
    surface = [line for line in out.splitlines() if line.strip()]
    before_surface = list(surface)

    ex_before = rsg.base_excludes(str(REPO_ROOT), "5a7d91f8^")
    ex_after = rsg.base_excludes(str(REPO_ROOT), "5a7d91f8")

    uncovered_before = rsg.uncovered(surface, ex_before)
    uncovered_after = rsg.uncovered(surface, ex_after)

    assert surface == before_surface
    proof_before = [p for p in uncovered_before if p.startswith(FIXTURE_PREFIX)]
    proof_after = [p for p in uncovered_after if p.startswith(FIXTURE_PREFIX)]
    assert len(proof_before) == 34
    assert len(proof_after) == 0
