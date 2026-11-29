"""Regression tests wiring claude/fixtures/routing-guard/ into pytest."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent
REPO_ROOT = FIXTURE_DIR.parents[2]
VERIFY_SH = REPO_ROOT / "claude" / "scripts" / "verify-routing.sh"
RENDER_PY = REPO_ROOT / "claude" / "scripts" / "render-routing-digest.py"
RENDERER_FIXTURES = FIXTURE_DIR / "renderer-fixtures"


@pytest.mark.parametrize(
    ("fixture_name", "expected_rc"),
    [
        ("control.yaml", 0),
        ("bare-integer-version.yaml", 2),
        ("invalid-active-provider.yaml", 1),
        ("missing-tier-in-provider.yaml", 1),
        ("unresearched-active-provider.yaml", 1),
    ],
)
def test_verify_routing_yaml_fixtures(fixture_name, expected_rc):
    env = {**os.environ, "SSOT": str(FIXTURE_DIR / fixture_name)}
    proc = subprocess.run(
        ["bash", str(VERIFY_SH), "--core"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == expected_rc, (
        f"{fixture_name}: expected rc={expected_rc}, got {proc.returncode}\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )


def test_renderer_refuses_corrupt_or_legacy_markers(tmp_path):
    # missing-markers.md without --install => exit 2
    missing = tmp_path / "missing-markers.md"
    shutil.copy2(RENDERER_FIXTURES / "missing-markers.md", missing)
    r1 = subprocess.run(
        [sys.executable, str(RENDER_PY), "--variant", "v0", "--target", str(missing)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert r1.returncode == 2, r1.stdout + r1.stderr

    # duplicate-markers.md with and without --install => exit 2
    dup = tmp_path / "duplicate-markers.md"
    shutil.copy2(RENDERER_FIXTURES / "duplicate-markers.md", dup)
    for extra in ([], ["--install"]):
        r2 = subprocess.run(
            [sys.executable, str(RENDER_PY), "--variant", "v0", "--target", str(dup), *extra],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 2, r2.stdout + r2.stderr

    # old-integer-marker.md even with --install => exit 2
    old = tmp_path / "old-integer-marker.md"
    shutil.copy2(RENDERER_FIXTURES / "old-integer-marker.md", old)
    r3 = subprocess.run(
        [sys.executable, str(RENDER_PY), "--variant", "v0", "--target", str(old), "--install"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert r3.returncode == 2, r3.stdout + r3.stderr


def test_renderer_prose_mention_is_drift_not_corruption():
    proc = subprocess.run(
        [
            sys.executable,
            str(RENDER_PY),
            "--variant", "v0",
            "--target", str(RENDERER_FIXTURES / "prose-marker-mention.md"),
            "--check",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr


def test_renderer_refuses_oversized_source_template(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            str(RENDER_PY),
            "--variant", "v0",
            "--source", str(RENDERER_FIXTURES / "oversized-source-template.md"),
            "--target", str(tmp_path / "fresh.md"),
            "--install",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert not (tmp_path / "fresh.md").exists()


REAL_SSOT = REPO_ROOT / "claude" / "model-routing.yaml"


def _verify(tmp_path, *flags, edit=None, **env_extra):
    """Run the guard on the real SSOT, optionally with one (old, new) edit."""
    env = {**os.environ, "SSOT": str(REAL_SSOT), "AGENTS_DIR": str(tmp_path / "no-agents"), **env_extra}
    if "DIGEST_TARGET" not in env_extra:
        env.pop("DIGEST_TARGET", None)
    if edit:
        env["SSOT"] = str(_edited_ssot(tmp_path, *edit))
    return subprocess.run(["bash", str(VERIFY_SH), *flags], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True)


def _edited_ssot(tmp_path, old, new):
    text = REAL_SSOT.read_text(encoding="utf-8")
    assert old in text, f"SSOT no longer contains {old!r}"
    path = tmp_path / "ssot.yaml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def test_full_checks_the_digest(tmp_path):
    assert _verify(tmp_path, "--full").returncode == 0
    stale = tmp_path / "stale.md"
    stale.write_text("<!-- BEGIN ROUTING -->\nstale\n<!-- END ROUTING -->\n", encoding="utf-8")
    proc = _verify(tmp_path, "--full", DIGEST_TARGET=str(stale))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "DRIFT" in proc.stderr


def _agents(tmp_path, **frontmatter):
    agents = tmp_path / "agents"
    agents.mkdir()
    for name, body in frontmatter.items():
        (agents / f"{name.replace('_', '-')}.md").write_text(f"---\n{body}\n---\n", encoding="utf-8")
    return str(agents)


GOOD_AGENT = "model: claude-sonnet-5-5\neffort: medium"  # unit-test-fixer: workhorse / standard


def test_strict_fails_on_unknown_agent(tmp_path):
    agents = _agents(tmp_path, unit_test_fixer=GOOD_AGENT, nobody_knows=GOOD_AGENT)
    assert _verify(tmp_path, "--core", AGENTS_DIR=agents).returncode == 0
    proc = _verify(tmp_path, "--core", "--strict", AGENTS_DIR=agents)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "unknown agent 'nobody-knows'" in proc.stderr


def test_agent_frontmatter_drift_fails(tmp_path):
    # (a) wrong model; (b) an effort: key on a row pinned `effort: unset`
    agents = _agents(
        tmp_path,
        unit_test_fixer="model: claude-opus-5-5\neffort: medium",
        linting_fixer="model: claude-haiku-5-5\neffort: low",
    )
    proc = _verify(tmp_path, "--core", AGENTS_DIR=agents)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "agent 'unit-test-fixer' model" in proc.stderr
    assert "agent 'linting-fixer' (no-effort-dial tier)" in proc.stderr


def test_resolver_failure_fails_check_f(tmp_path):
    # drops the mandatory `standard` intent; only check (f) looks at that
    proc = _verify(tmp_path, "--core",
                   edit=("workhorse:         { light: low,      standard: medium,", "workhorse:         { light: low,     "))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "resolve('standard_build', 'anthropic') raised" in proc.stderr


FLOORED_ROW = (
    "linchpin:       { tier: frontier_reasoner, effort: thorough }",
    "linchpin:       { tier: frontier_reasoner, effort: thorough, min_tier: frontier_reasoner }",
)


def test_min_tier_row_survives_guard_and_renderer(tmp_path):
    proc = _verify(tmp_path, "--full", "--strict", edit=FLOORED_ROW)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    resolved = [line for line in proc.stdout.splitlines() if "every task_class resolves" in line]
    assert resolved and all("linchpin" in line and "mechanical" in line for line in resolved)

    target = tmp_path / "digest.md"
    render = subprocess.run(
        [sys.executable, str(RENDER_PY), "--yaml", str(tmp_path / "ssot.yaml"),
         "--target", str(target), "--install"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert render.returncode == 0, render.stdout + render.stderr
    assert "unresolved(" not in target.read_text(encoding="utf-8")
    assert "linchpin" in target.read_text(encoding="utf-8")


def test_missing_consumers_table_fails_the_guard(tmp_path):
    proc = _verify(tmp_path, "--core", edit=("\nconsumers:\n", "\nrenamed:\n"))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "consumers" in proc.stderr


def test_empty_consumers_table_fails_the_guard(tmp_path):
    ssot = tmp_path / "empty.yaml"
    text = REAL_SSOT.read_text(encoding="utf-8")
    head, tail = text.split("\nconsumers:\n", 1)
    rows = tail.split("\n")
    while rows and (not rows[0].strip() or rows[0].startswith((" ", "#"))):
        rows.pop(0)
    ssot.write_text(head + "\nconsumers:\n\n" + "\n".join(rows), encoding="utf-8")
    proc = _verify(tmp_path, "--core", SSOT=str(ssot))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "zero rows" in proc.stderr


def test_consumers_header_may_carry_a_comment(tmp_path):
    proc = _verify(tmp_path, "--core", edit=("\nconsumers:\n", "\nconsumers:  # who follows this file\n"))
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_unknown_min_tier_fails_the_guard(tmp_path):
    proc = _verify(tmp_path, "--core", edit=(FLOORED_ROW[0], FLOORED_ROW[1].replace(
        "min_tier: frontier_reasoner", "min_tier: frontier")))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "missing tier(s) ['frontier']" in proc.stderr
