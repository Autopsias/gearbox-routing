"""Deterministic clean-home and multi-client installation tests for /repo-review."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL_SRC = REPO_ROOT / "skills" / "repo-review"
SYNC_SCRIPT = REPO_ROOT / "skills" / "codex-skill-sync" / "scripts" / "sync_from_claude.py"
PLAN_BUILDER_REF = REPO_ROOT / "skills" / "plan-builder" / "references" / "repo-review.md"

_PUBLIC_ROUTING_TEMPLATE = """\
# THIS GRID IS AN ILLUSTRATION. IT IS NOT ANY DEPLOYMENT'S REAL POLICY.
version: "2.9.0"
active_provider: {active_provider}
task_classes:
  mechanical:     {{ tier: cheap_fast,        effort: light    }}
  standard_build: {{ tier: workhorse,         effort: standard }}
  deep_reasoning: {{ tier: frontier_reasoner, effort: thorough }}
codex_peer:
  lane: orchestrator_lane
  data_sensitivity_guard:
    enabled: true
    deny_terms:
      - client-confidential
{opt_in_block}\
orchestrator_lane: {{ vendor: openai, model_example: gpt-6.2-astra, effort: standard }}
providers:
  anthropic:
    calibration: {{ status: researched, research_ref: "ILLUSTRATIVE PROFILE" }}
    models: {{ cheap_fast: claude-haiku-5-5, workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }}
    effort:
      control: effort
      map:
        cheap_fast: {{ light: low, standard: medium, thorough: high }}
        workhorse: {{ light: low, standard: medium, thorough: high }}
        frontier_reasoner: {{ light: low, standard: medium, thorough: high }}
    escalation:
      effort_ladder: {{ workhorse: [medium, high], frontier_reasoner: [low, medium, high] }}
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
  openai:
    calibration: {{ status: researched, research_ref: "ILLUSTRATIVE PROFILE" }}
    models: {{ cheap_fast: gpt-6-luna, workhorse: gpt-6.2-sol, frontier_reasoner: gpt-6.2-astra }}
    effort:
      control: reasoning_effort
      map:
        cheap_fast: {{ light: low, standard: medium, thorough: high }}
        workhorse: {{ light: low, standard: medium, thorough: high }}
        frontier_reasoner: {{ light: low, standard: medium, thorough: high }}
    escalation:
      effort_ladder: {{ workhorse: [medium, high], frontier_reasoner: [medium, high] }}
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
  gemini:
    calibration: {{ status: researched, research_ref: "ILLUSTRATIVE PROFILE" }}
    models: {{ cheap_fast: gemini-3.5-flash-lite, workhorse: gemini-4-hydrogen, frontier_reasoner: gemini-4-neon }}
    effort:
      control: thinking_level
      map:
        cheap_fast: {{ light: minimal, standard: low, thorough: medium }}
        workhorse: {{ light: low, standard: medium, thorough: high }}
        frontier_reasoner: {{ light: low, standard: medium, thorough: high }}
    escalation:
      effort_ladder: {{ workhorse: [medium, high], frontier_reasoner: [medium, high] }}
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
"""

_TARGETS = ("10x cost reduction", "10x speed", "quality", "performance", "cost limit")
_PROMPT_CONSTRAINTS = (
    "10x cost reduction: at most 10% of baseline cost per successful result with no loss of performance or quality",
    "10x speed: at most 10% of end-to-end time or 10x throughput with no quality loss",
    "cost change per successful result against the stated cost limit",
    "If cost rises without a limit, leave affordability unresolved",
)
_FINDING_PAYLOAD: dict[str, Any] = {
    "summary": "10x cost reduction: batch requests at apps/api/main.py:2. 10x speed: unknown baseline and cost limit.",
    "dimensions_covered": ["architecture", "testing", "security"],
    "findings": [
        {
            "id": "F-101",
            "severity": "medium",
            "dimension": "Robustness and engineering practices",
            "title": "Validate empty request payload",
            "evidence": "apps/api/main.py:2 returns without checking empty input",
            "recommendation": "Reject empty input explicitly in handle().",
            "paths": ["apps/api/main.py:2"],
        }
    ],
}


def _copy_portable_skill(dest_skill_dir: Path) -> Path:
    """Copy the portable repo-review skill without tests or bytecode caches."""
    dest_skill_dir.parent.mkdir(parents=True, exist_ok=True)

    def _ignore(_src: str, names: list[str]) -> set[str]:
        return {
            n
            for n in names
            if n == "__pycache__"
            or n.endswith(".pyc")
            or n.startswith("test_")
            or n.startswith("_test_")
            or n.endswith("_fixture.py")
        }

    shutil.copytree(SKILL_SRC, dest_skill_dir, ignore=_ignore)
    return dest_skill_dir


def _write_public_routing(
    dest_file: Path,
    *,
    active_provider: str = "anthropic",
    opt_in_repo: Path | None = None,
    local_policy: bool = False,
) -> Path:
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    opt_in_block = ""
    if opt_in_repo is not None:
        opt_in_block = (
            "    egress_opt_ins:\n"
            f'      - repo_path: "{os.path.realpath(str(opt_in_repo))}"\n'
            '        expires: "2099-12-31"\n'
        )
    text = _PUBLIC_ROUTING_TEMPLATE.format(active_provider=active_provider, opt_in_block=opt_in_block)
    if local_policy:
        text = text.replace(
            "# THIS GRID IS AN ILLUSTRATION. IT IS NOT ANY DEPLOYMENT'S REAL POLICY.\n",
            "# Local test policy.\n",
        ).replace('"ILLUSTRATIVE PROFILE"', '"local-test-profile"')
    dest_file.write_text(text, encoding="utf-8")
    return dest_file


def _make_nested_apps_api_repo(base_dir: Path, *, extra_files: int = 12) -> Path:
    """Create a sample repo with nested apps/api manifests, lockfiles, and source files."""
    repo = base_dir / "nested-demo"
    api = repo / "apps" / "api"
    src = repo / "src"
    api.mkdir(parents=True)
    src.mkdir(parents=True)
    (repo / "README.md").write_text("# Nested Demo\n", encoding="utf-8")
    (api / "pyproject.toml").write_text('[project]\nname = "api"\nversion = "0.1.0"\n', encoding="utf-8")
    (api / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (api / "package.json").write_text('{"name": "api-web", "version": "0.1.0"}\n', encoding="utf-8")
    (api / "package-lock.json").write_text('{"name": "api-web", "lockfileVersion": 3}\n', encoding="utf-8")
    (api / "main.py").write_text("def handle(x: str) -> str:\n    return x\n", encoding="utf-8")
    for idx in range(extra_files):
        (src / f"mod_{idx:02d}.py").write_text(f"VALUE = {idx}\n", encoding="utf-8")
    return repo


def _clean_env(home_dir: Path, *, path_dirs: list[str] | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    py_dir = str(Path(sys.executable).resolve().parent)
    dirs = list(path_dirs or []) + [py_dir, "/usr/bin", "/bin"]
    env = {
        "HOME": str(home_dir),
        "PATH": os.pathsep.join(dirs),
        "TMPDIR": str(home_dir / "tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    (home_dir / "tmp").mkdir(parents=True, exist_ok=True)
    if extra:
        env.update(extra)
    return env


def _write_cli_shim(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / name
    exe.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body), encoding="utf-8")
    os.chmod(exe, 0o700)
    return exe


def _install_fake_mixed_clis(bin_dir: Path, *, agy_offline: bool = False) -> None:
    payload_json = json.dumps(_FINDING_PAYLOAD)
    _write_cli_shim(
        bin_dir,
        "gitleaks",
        """\
        import sys
        raise SystemExit(0)
        """,
    )
    _write_cli_shim(
        bin_dir,
        "claude",
        f"""\
        import json, sys
        if "--help" in sys.argv:
            print("Usage: claude [options]")
            print("  --effort <level>  Effort level for the current session (low, medium, high)")
            raise SystemExit(0)
        model = "claude-opus-5-5"
        assert all(term in sys.argv[sys.argv.index("-p") + 1] for term in {_PROMPT_CONSTRAINTS!r})
        schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
        assert all(term in schema["properties"]["summary"]["description"] for term in {_PROMPT_CONSTRAINTS!r})
        effort = "high"
        for i, a in enumerate(sys.argv):
            if a == "--model" and i + 1 < len(sys.argv):
                model = sys.argv[i + 1]
            if a == "--effort" and i + 1 < len(sys.argv):
                effort = sys.argv[i + 1]
        print(json.dumps({{
            "type": "result", "subtype": "success", "is_error": False,
            "model": model, "output_config": {{"effort": effort}},
            "total_cost_usd": 0.05, "structured_output": json.loads({payload_json!r}),
        }}))
        """,
    )
    _write_cli_shim(
        bin_dir,
        "codex",
        f"""\
        import json, sys
        from pathlib import Path
        if sys.argv[1:3] == ["debug", "models"]:
            print(json.dumps({{"models": [{{
                "slug": "gpt-6.2-astra", "display_name": "GPT-6.2 Astra",
                "default_reasoning_level": "medium",
                "supported_reasoning_levels": [
                    {{"effort": "medium", "description": "Balanced"}},
                    {{"effort": "high", "description": "Deep"}},
                ],
                "visibility": "list", "supported_in_api": True, "priority": 1,
            }}]}}))
            raise SystemExit(0)
        model = "gpt-6.2-astra"
        prompt = sys.stdin.readline()
        assert all(term in prompt for term in {_PROMPT_CONSTRAINTS!r})
        for i, a in enumerate(sys.argv):
            if a == "-m" and i + 1 < len(sys.argv):
                model = sys.argv[i + 1]
            if a == "-o" and i + 1 < len(sys.argv):
                Path(sys.argv[i + 1]).write_text({payload_json!r}, encoding="utf-8")
        print(json.dumps({{"type": "turn.completed", "model": model, "reasoning_effort": "high", "cost_usd": 0.04}}))
        """,
    )
    if agy_offline:
        _write_cli_shim(
            bin_dir,
            "agy",
            """\
            import sys
            sys.stderr.write("network unreachable\\n")
            raise SystemExit(1)
            """,
        )
    else:
        _write_cli_shim(
            bin_dir,
            "agy",
            f"""\
            import json, sys
            if sys.argv[1:2] == ["models"]:
                print("gemini-4-neon-medium  Gemini 4 Neon (Medium)")
                print("gemini-4-neon-high  Gemini 4 Neon (High)")
                raise SystemExit(0)
            model = "gemini-4-neon-high"
            # the real CLI gets no prompt in -p: the packet arrives as stream-json user turns on stdin
            assert sys.argv[sys.argv.index("-p") + 1] == ""
            turns = [json.loads(line) for line in sys.stdin.read().splitlines() if line.strip()]
            assert all(term in turns[-1]["message"]["content"] for term in {_PROMPT_CONSTRAINTS!r})
            for i, a in enumerate(sys.argv):
                if a == "--model" and i + 1 < len(sys.argv):
                    model = sys.argv[i + 1]
            print(json.dumps({{
                "status": "SUCCESS", "model": model, "effort": "high",
                "cost_usd": 0.02, "structured_output": json.loads({payload_json!r}),
            }}))
            """,
        )


def _extract_last_json_object(stdout: str) -> dict[str, Any]:
    start = stdout.find("{")
    assert start >= 0, f"expected JSON object in stdout, got: {stdout!r}"
    return dict(json.loads(stdout[start:]))


def test_clean_home_layouts_and_codex_mirror_override(tmp_path: Path) -> None:
    """Verify Claude, Codex (via sync_from_claude.py), Antigravity, and Claude-compatible layouts."""
    assert not (SKILL_SRC / "codex").exists(), "G-06 forbids creating skills/repo-review/codex/"

    home = tmp_path / "home"
    claude_dir = home / ".claude"
    agents_skills = home / ".agents" / "skills"
    codex_ports = home / ".codex" / "skills"
    agy_dir = home / ".gemini" / "config"
    glm_dir = home / ".claude-glm"

    _copy_portable_skill(claude_dir / "skills" / "repo-review")
    _write_public_routing(claude_dir / "model-routing.yaml", active_provider="anthropic")
    (claude_dir / "CLAUDE.md").write_text("# Clean Claude Home\n", encoding="utf-8")

    # Mirror Claude -> Codex via the canonical sync_from_claude.py path.
    sync_env = _clean_env(
        home,
        extra={
            "CLAUDE_DIR": str(claude_dir),
            "GEARBOX_AGENT_SKILLS": str(agents_skills),
            "GEARBOX_CODEX_SKILLS": str(codex_ports),
        },
    )
    proc = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--apply"],
        env=sync_env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"sync_from_claude failed: {proc.stderr}\n{proc.stdout}"

    mirrored_skill = agents_skills / "repo-review" / "SKILL.md"
    assert mirrored_skill.is_file()
    assert (agents_skills / "repo-review" / "references" / "opening-questions.md").is_file()
    assert (agents_skills / "repo-review" / "scripts" / "review_run.py").is_file()

    mirrored_text = mirrored_skill.read_text(encoding="utf-8")
    assert "<!-- codex-skill-sync source=" in mirrored_text
    assert "only when no safe" in mirrored_text
    assert "override any generic" in mirrored_text
    assert "1. Current model" in mirrored_text
    assert "2. Choose models" in mirrored_text
    assert "3. All providers" in mirrored_text
    assert "1. Start review" in mirrored_text
    assert "10x challenge" in mirrored_text
    actions = mirrored_text.split("**High-leverage next**", 1)[1].split("**Delete / unhobble**", 1)[0]
    assert all(term in actions for term in _TARGETS)
    rubric = (mirrored_skill.parent / "references/review-rubric.md").read_text(encoding="utf-8")
    challenge = rubric.split("## 10x challenge", 1)[1].split("## Rating scale", 1)[0]
    cost, speed = challenge.split("**10x speed**")
    assert "10x cost reduction" in cost and "Preserve performance and quality" in cost
    assert "Preserve quality" in speed and "cost limit" in speed
    assert "If cost rises without a stated limit, mark affordability unresolved" in speed

    # Antigravity layout (public install.sh --platform antigravity shape)
    _copy_portable_skill(agy_dir / "skills" / "repo-review")
    _write_public_routing(agy_dir / "claude" / "model-routing.yaml", active_provider="gemini")
    (agy_dir / "AGENTS.md").write_text("# Clean Antigravity Home\n", encoding="utf-8")

    # Claude-compatible profile layout (CLAUDE_CONFIG_DIR)
    _copy_portable_skill(glm_dir / "skills" / "repo-review")
    _write_public_routing(glm_dir / "model-routing.yaml", active_provider="anthropic")
    (glm_dir / "glm-models.json").write_text(
        json.dumps({"models": {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"}}),
        encoding="utf-8",
    )

    # All four layouts load their own routing policy cleanly with no private imports.
    repo = _make_nested_apps_api_repo(tmp_path)
    cases = [
        ("claude", claude_dir / "skills" / "repo-review", {}),
        ("codex-mirror", agents_skills / "repo-review", {}),
        ("antigravity", agy_dir / "skills" / "repo-review", {}),
        ("claude-compatible", glm_dir / "skills" / "repo-review", {"CLAUDE_CONFIG_DIR": str(glm_dir)}),
    ]
    for label, skill_dir, extra_env in cases:
        res = subprocess.run(
            [sys.executable, str(skill_dir / "scripts" / "review_run.py"), str(repo), "--unattended", "--format", "json"],
            env=_clean_env(home, extra=extra_env),
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert res.returncode == 0, f"{label} failed: {res.stderr}\n{res.stdout}"
        data = _extract_last_json_object(res.stdout)
        assert data["status"] == "host_handoff", f"{label}: {data}"
        assert data["selection"]["confirmed"] is True


def test_public_base_layout_changed_install_path_no_planner(tmp_path: Path) -> None:
    """Basic public installation at a changed path works with no planner and no private scripts."""
    home = tmp_path / "empty-home"
    home.mkdir()
    install_root = tmp_path / "custom" / "nested" / "gearbox-base"
    skill_dir = _copy_portable_skill(install_root / "skills" / "repo-review")
    _write_public_routing(install_root / "claude" / "model-routing.yaml", active_provider="anthropic")
    (install_root / "CLAUDE.md").write_text("# Public Base Layout\n", encoding="utf-8")

    assert not (install_root / "skills" / "plan-builder").exists()
    assert not (install_root / "scripts").exists()

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    repo = _make_nested_apps_api_repo(tmp_path)
    run_env = _clean_env(home, extra={"PYTHONPATH": ""})

    # Verify routing auto-discovers <install_root>/claude/model-routing.yaml without --routing or ~/.claude.
    cat_proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "review_models.py"), "--format", "json"],
        env=run_env,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert cat_proc.returncode == 0, cat_proc.stderr
    cat_data = json.loads(cat_proc.stdout)
    assert cat_data["discovery_meta"]["routing_source"] == "public_example"
    assert cat_data["current_session"]["status"] == "selectable"

    # Interactive current-only questionnaire in the public base layout.
    run_proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "review_run.py"), str(repo), "--format", "json"],
        input="1\n1\n1\n",
        env=run_env,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert run_proc.returncode == 0, f"{run_proc.stderr}\n{run_proc.stdout}"
    out = _extract_last_json_object(run_proc.stdout)
    assert out["status"] == "host_handoff"
    assert out["selection"]["confirmed"] is True


def test_missing_optional_helpers_and_offline_host(tmp_path: Path) -> None:
    """Missing tiktoken/CLIs and offline agy degrade cleanly without blocking the review."""
    home = tmp_path / "home"
    install_root = tmp_path / "public-base"
    skill_dir = _copy_portable_skill(install_root / "skills" / "repo-review")
    _write_public_routing(install_root / "claude" / "model-routing.yaml")
    repo = _make_nested_apps_api_repo(tmp_path)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    # 1. Missing optional helpers: block tiktoken via shadow module and provide empty bin PATH (no CLIs).
    shadow_dir = tmp_path / "no-tiktoken"
    shadow_dir.mkdir()
    (shadow_dir / "tiktoken.py").write_text("raise ImportError('tiktoken absent')\n", encoding="utf-8")
    env_no_helpers = _clean_env(home, extra={"PYTHONPATH": str(shadow_dir)})

    inv_proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "repo_inventory.py"), str(repo), "--format", "json"],
        env=env_no_helpers,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert inv_proc.returncode == 0, inv_proc.stderr
    inv_data = json.loads(inv_proc.stdout)
    assert "apps/api/pyproject.toml" in inv_data["manifests"]["build_and_task"]

    cat_proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "review_models.py"), "--format", "json"],
        env=env_no_helpers,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert cat_proc.returncode == 0, cat_proc.stderr
    cat_data = json.loads(cat_proc.stdout)
    assert cat_data["current_session"]["status"] == "selectable"

    # 2. Offline host: agy fails with network error while claude + codex remain local.
    _write_public_routing(install_root / "claude" / "model-routing.yaml", local_policy=True)
    offline_bin = tmp_path / "offline-bin"
    _install_fake_mixed_clis(offline_bin, agy_offline=True)
    env_offline = _clean_env(home, path_dirs=[str(offline_bin)])
    off_proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "review_models.py"), "--format", "json"],
        env=env_offline,
        cwd=str(work_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert off_proc.returncode == 0, off_proc.stderr
    off_data = json.loads(off_proc.stdout)
    google_entries = off_data["providers"].get("google", [])
    assert google_entries and all(e["status"] == "unknown" for e in google_entries)
    assert any(e["status"] == "selectable" for e in off_data["providers"].get("anthropic", []))


def _run_installed(
    script: Path, args: list[str], *, env: dict[str, str], cwd: Path, stdin: str | None = None, timeout: int = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        input=stdin,
        env=env,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def test_reversed_constraints_fail_even_with_all_keywords(tmp_path: Path) -> None:
    _install_fake_mixed_clis(tmp_path)
    env = _clean_env(tmp_path)
    prompt = ". ".join(_PROMPT_CONSTRAINTS)
    for requirement, reversal in (
        ("no loss of performance or quality", "a loss of performance or quality"),
        ("no quality loss", "a quality loss"),
        ("leave affordability unresolved", "accept any increase"),
    ):
        wrong = prompt.replace(requirement, reversal)
        assert wrong != prompt and all(term in wrong for term in _TARGETS)
        result = _run_installed(tmp_path / "codex", [], env=env, cwd=tmp_path, stdin=wrong)
        assert result.returncode != 0 and "AssertionError" in result.stderr


def test_simulated_mixed_providers_complete_questionnaire_and_handoff(tmp_path: Path) -> None:
    """Exercise the complete questionnaire, consecutive mixed-provider execution, and synthesis."""
    home = tmp_path / "home"
    install_root = tmp_path / "installed"
    skill_dir = _copy_portable_skill(install_root / "skills" / "repo-review")
    repo = _make_nested_apps_api_repo(tmp_path)
    _write_public_routing(install_root / "claude" / "model-routing.yaml", opt_in_repo=repo, local_policy=True)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    fake_bin = tmp_path / "fake-bin"
    _install_fake_mixed_clis(fake_bin, agy_offline=False)
    run_env = _clean_env(home, path_dirs=[str(fake_bin)])

    pkt_json = tmp_path / "private-out" / "packet.json"
    run_json = tmp_path / "private-out" / "run.json"
    handoff_json = tmp_path / "private-out" / "handoff.json"
    scripts_dir = skill_dir / "scripts"

    # Full interactive path:
    # Q1 invalid "99" -> re-prompt -> "2" (Choose models) -> custom list "claude-opus-5-5, gpt-6.2-astra"
    # Q2 invalid "ultra" -> re-prompt -> "high"
    # Confirm -> "2" (Change choices) -> Q1 "3" (All providers) -> Q2 "high" -> Confirm "1" (Start review)
    answers = "99\n2\nclaude-opus-5-5, gpt-6.2-astra\nultra\nhigh\n2\n3\nhigh\n1\n"
    proc = _run_installed(
        scripts_dir / "review_run.py",
        [str(repo), "--packet-out", str(pkt_json), "--format", "json"],
        env=run_env, cwd=work_dir, stdin=answers, timeout=60,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    report = _extract_last_json_object(proc.stdout)
    assert report["status"] == "completed", report
    assert report["verdict_issued"] is True
    assert report["max_concurrent_active"] == 1
    assert report["inventory_runs"] == 1
    assert report["completed_count"] == 3
    assert [r["destination_provider"] for r in report["records"]] == ["anthropic", "openai", "google"]
    assert all(r["result"]["review_payload"]["summary"] == _FINDING_PAYLOAD["summary"] for r in report["records"])

    # Original packet preserved unmodified in private storage and in report output.
    assert pkt_json.is_file()
    assert json.loads(pkt_json.read_text(encoding="utf-8"))["packet_digest"] == report["packet_digest"]
    assert isinstance(report.get("packet"), dict) and report["packet"]["packet_digest"] == report["packet_digest"]
    run_json.parent.mkdir(parents=True, exist_ok=True)
    run_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Synthesize consumes unmodified original packet directly (no digest replacement).
    synth = _run_installed(
        scripts_dir / "review_findings.py",
        ["synthesize", str(repo), "--packet", str(pkt_json), "--run-report", str(run_json),
         "--handoff-out", str(handoff_json), "--format", "json"],
        env=run_env, cwd=work_dir,
    )
    assert synth.returncode == 0, f"synthesize failed: {synth.stderr}\n{synth.stdout}"
    assert handoff_json.is_file()
    handoff = json.loads(handoff_json.read_text(encoding="utf-8"))
    assert handoff["schema_version"] == "repo-review-handoff/v1"
    assert len(handoff["reviewers"]) == 3
    assert handoff["rejected_claims"] == []
    assert "batch requests" not in json.dumps(handoff)
    assert len(handoff["issues"]) + len(handoff["open_questions"]) == 1

    # Synthesize also works directly from unmodified runner output without --packet.
    synth_emb = _run_installed(
        scripts_dir / "review_findings.py",
        ["synthesize", str(repo), "--run-report", str(run_json), "--format", "json"],
        env=run_env, cwd=work_dir,
    )
    assert synth_emb.returncode == 0, f"embedded synthesize failed: {synth_emb.stderr}\n{synth_emb.stdout}"
    markdown = _run_installed(
        scripts_dir / "review_findings.py", ["synthesize", str(repo), "--run-report", str(run_json)],
        env=run_env, cwd=work_dir,
    )
    assert markdown.returncode == 0, markdown.stderr
    actions = markdown.stdout.split("### High-leverage next", 1)[1].split("### Delete / unhobble", 1)[0]
    assert "**10x cost reduction** — Unverified" in actions
    assert "**10x speed** — Unverified" in actions
    assert "- None." not in actions and "batch requests" not in markdown.stdout

    # A substituted packet built separately (different selection/recipients) MUST fail with packet_digest_mismatch.
    sub_proc = _run_installed(scripts_dir / "review_packet.py", [str(repo), "--format", "json"], env=run_env, cwd=work_dir)
    assert sub_proc.returncode == 0, sub_proc.stderr
    sub_pkt = json.loads(sub_proc.stdout)
    assert sub_pkt["packet_digest"] != report["packet_digest"]
    sub_pkt_json = tmp_path / "private-out" / "substituted_packet.json"
    sub_pkt_json.write_text(json.dumps(sub_pkt, indent=2), encoding="utf-8")
    synth_bad = _run_installed(
        scripts_dir / "review_findings.py",
        ["synthesize", str(repo), "--packet", str(sub_pkt_json), "--run-report", str(run_json), "--format", "json"],
        env=run_env, cwd=work_dir,
    )
    assert synth_bad.returncode != 0
    assert "packet_digest_mismatch" in synth_bad.stderr


def test_nested_apps_api_manifest_lockfile_and_truncation_installed(tmp_path: Path) -> None:
    """Installed entry captures nested apps/api manifests/lockfiles and surfaces truncation."""
    home = tmp_path / "home"
    skill_dir = _copy_portable_skill(tmp_path / "opt" / "skills" / "repo-review")
    repo = _make_nested_apps_api_repo(tmp_path, extra_files=14)
    env = _clean_env(home)

    full = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "repo_inventory.py"), str(repo), "--format", "json"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert full.returncode == 0, full.stderr
    full_data = json.loads(full.stdout)
    assert "apps/api/pyproject.toml" in full_data["manifests"]["build_and_task"]
    assert "apps/api/package.json" in full_data["manifests"]["build_and_task"]
    assert "apps/api/uv.lock" in full_data["manifests"]["lockfiles"]
    assert "apps/api/package-lock.json" in full_data["manifests"]["lockfiles"]
    assert full_data["repo"]["scan_truncated"] is False

    trunc = subprocess.run(
        [
            sys.executable,
            str(skill_dir / "scripts" / "repo_inventory.py"),
            str(repo),
            "--max-files",
            "4",
            "--format",
            "json",
        ],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert trunc.returncode == 0, trunc.stderr
    trunc_data = json.loads(trunc.stdout)
    assert trunc_data["repo"]["scan_truncated"] is True
    assert trunc_data["repo"]["total_files_scanned"] == 4


def test_distribution_safety_no_private_paths_or_provider_grants() -> None:
    """Distributed skill files contain no private paths or provider permission grants."""
    forbidden = [
        (re.compile(r"/Users/[A-Za-z0-9._-]+"), "private macOS home path"),
        (re.compile(r"\byour-private-harness\b"), "private repo name"),
        (re.compile(r"\bprivate-user-name\b", re.I), "private username"),
        (re.compile(r"\b(?:PrivateOrgName|PrivateProjectName)\b"), "private org/project name"),
        (re.compile(r"permissions\.allow|--dangerously-skip-permissions|approval_policy\s*=\s*never|--yolo"), "provider grant"),
    ]
    files = [
        p
        for p in SKILL_SRC.rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and not p.name.startswith(("test_", "_test_"))
        and not p.name.endswith("_fixture.py")
    ]
    files.append(PLAN_BUILDER_REF)

    hits: list[str] = []
    for path in sorted(files):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pat, label in forbidden:
            if m := pat.search(text):
                hits.append(f"{path.relative_to(REPO_ROOT)}: {label} ({m.group(0)!r})")
    assert not hits, "distribution safety violations:\n" + "\n".join(hits)


def test_negative_control_absent_skill_vs_positive_control_installed(tmp_path: Path) -> None:
    """Demonstrate failure when the skill is absent and success once installed."""
    home = tmp_path / "home"
    home.mkdir()
    repo = _make_nested_apps_api_repo(tmp_path)
    env = _clean_env(home)

    # Negative control 1: absent skill entry fails with non-zero exit.
    absent_entry = home / "skills" / "repo-review" / "scripts" / "review_run.py"
    neg_proc = subprocess.run(
        [sys.executable, str(absent_entry), str(repo), "--unattended", "--format", "json"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert neg_proc.returncode != 0

    # Negative control 2: top-level-only scan (pre-fix public behavior) misses apps/api manifests/lockfiles.
    top_level_names = {p.name for p in repo.iterdir() if p.is_file()}
    assert "pyproject.toml" not in top_level_names
    assert "uv.lock" not in top_level_names

    # Positive control: install skill and verify both review_run.py and nested repo_inventory.py succeed.
    skill_dir = _copy_portable_skill(home / "skills" / "repo-review")
    _write_public_routing(home / "claude" / "model-routing.yaml")
    pos_run = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "review_run.py"), str(repo), "--unattended", "--format", "json"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert pos_run.returncode == 0, pos_run.stderr
    assert _extract_last_json_object(pos_run.stdout)["status"] == "host_handoff"

    pos_inv = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "repo_inventory.py"), str(repo), "--format", "json"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert pos_inv.returncode == 0, pos_inv.stderr
    pos_inv_data = json.loads(pos_inv.stdout)
    assert "apps/api/pyproject.toml" in pos_inv_data["manifests"]["build_and_task"]
    assert "apps/api/uv.lock" in pos_inv_data["manifests"]["lockfiles"]
