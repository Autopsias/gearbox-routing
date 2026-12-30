#!/usr/bin/env python3
"""eval_fixtures.py — isolated temporary git repos, catalogs, policies, and replay stubs.

Stdlib-only helper for eval_runner.py. Materializes purpose-built non-sensitive
repositories and local recording/replay stubs strictly inside temporary folders.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Mapping

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_EVALS_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _EVALS_DIR.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import review_cli_discovery as rcd  # noqa: E402
import review_findings_types as rft  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet_policy as rpp  # noqa: E402

EVAL_ROUTING_FIXTURE = """\
version: "2.9.0"
active_provider: anthropic
task_classes:
  mechanical:     { tier: cheap_fast,        effort: light    }
  standard_build: { tier: workhorse,         effort: standard }
  deep_reasoning: { tier: frontier_reasoner, effort: thorough }
codex_peer: { lane: orchestrator_lane }
orchestrator_lane: { vendor: openai, model_example: gpt-6.2-sol, effort: standard }
providers:
  anthropic:
    calibration: { status: researched, research_ref: "EVAL PROFILE" }
    models: { cheap_fast: claude-haiku-5-5, workhorse: claude-sonnet-5-5, frontier_reasoner: claude-opus-5-5 }
    effort:
      control: effort
      map:
        cheap_fast: { light: low, standard: medium, thorough: high }
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      effort_ladder: { workhorse: [medium, high], frontier_reasoner: [low, medium, high] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
  openai:
    calibration: { status: researched, research_ref: "EVAL PROFILE" }
    models: { cheap_fast: gpt-6-luna, workhorse: gpt-6.2-sol, frontier_reasoner: gpt-6.2-astra }
    effort:
      control: reasoning_effort
      map:
        cheap_fast: { light: low, standard: medium, thorough: high }
        workhorse: { light: low, standard: medium, thorough: high }
        frontier_reasoner: { light: low, standard: medium, thorough: high }
    escalation:
      effort_ladder: { workhorse: [medium, high], frontier_reasoner: [medium, high] }
      model_ladder: [cheap_fast, workhorse, frontier_reasoner]
"""

_QUEUE_STUB_BODY = textwrap.dedent(
    """\
    import json, sys, time
    from pathlib import Path

    queue_path = Path({queue_path!r})
    record_path = Path({record_path!r})
    stdin_bytes = sys.stdin.buffer.read()

    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    if not queue:
        sys.stderr.write("replay queue exhausted\\n")
        raise SystemExit(2)
    spec = queue.pop(0)
    queue_path.write_text(json.dumps(queue), encoding="utf-8")

    sleep_s = float(spec.get("sleep_seconds", 0.0))
    if sleep_s > 0:
        time.sleep(sleep_s)

    if spec.get("write_last_message") is not None:
        for idx, arg in enumerate(sys.argv):
            if arg == "-o" and idx + 1 < len(sys.argv):
                Path(sys.argv[idx + 1]).write_text(spec["write_last_message"], encoding="utf-8")

    entry = {{
        "argv": sys.argv,
        "stdin_len": len(stdin_bytes),
        "exit_code": int(spec.get("exit_code", 0)),
    }}
    existing = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else []
    existing.append(entry)
    record_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")

    if spec.get("stdout_text") is not None:
        sys.stdout.write(spec["stdout_text"])
        sys.stdout.flush()
    if spec.get("stderr_text"):
        sys.stderr.write(spec["stderr_text"])
        sys.stderr.flush()
    raise SystemExit(int(spec.get("exit_code", 0)))
    """
)


def _git_cmd(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Eval Fixture",
        "GIT_AUTHOR_EMAIL": "eval@example.com",
        "GIT_COMMITTER_NAME": "Eval Fixture",
        "GIT_COMMITTER_EMAIL": "eval@example.com",
    }
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def validate_safe_identifier(value: str, *, label: str = "identifier") -> str:
    """Validate that an identifier is a safe single path segment (no separators or traversal)."""
    text = str(value).strip()
    if not text or ".." in text or not _SAFE_ID_RE.match(text):
        raise ValueError(f"unsafe {label}: {value!r}")
    return text


def contained_subdir(base_dir: Path, name: str, *, label: str = "subdir") -> Path:
    """Resolve a direct child directory under base_dir and verify containment."""
    safe_name = validate_safe_identifier(name, label=label)
    base_real = base_dir.resolve()
    dest = (base_real / safe_name).resolve()
    if not dest.is_relative_to(base_real) or dest == base_real:
        raise ValueError(f"directory escapes base root: {name!r}")
    return dest


def _write_contained(root: Path, rel_path: str, content: str) -> Path:
    root_real = root.resolve()
    dest = (root_real / rel_path).resolve()
    if not dest.is_relative_to(root_real):
        raise ValueError(f"path escapes fixture root: {rel_path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(  # single-writer: isolated temp fixture
        content, encoding="utf-8"  # path-contained: verified by dest.is_relative_to(root_real) above
    )
    return dest


def materialize_case_repo(base_dir: Path, case: Mapping[str, Any]) -> Path:
    """Create a real temporary git repo with files and optional active plans."""
    safe_id = validate_safe_identifier(str(case.get("id", "")), label="case_id")
    repo = contained_subdir(base_dir, f"repo-{safe_id}", label="repo_dir")
    repo.mkdir(parents=True, exist_ok=True)
    for rel_path, content in case.get("files", {}).items():
        _write_contained(repo, str(rel_path), str(content))

    for plan in case.get("active_plans", []):
        slug = validate_safe_identifier(str(plan.get("slug", "")), label="plan_slug")
        cov_id = rft.compute_stable_issue_id(
            (rft.CitedLocation(str(plan["covered_path"]), int(plan["covered_line"]), int(plan["covered_line"])),),
            str(plan["covered_cause"]),
            str(plan["covered_behavior"]),
        )
        _write_contained(
            repo,
            f"_plans/{slug}/manifest.json",
            json.dumps({"slug": slug, "status": str(plan.get("status", "in_progress")), "title": str(plan["title"])}),
        )
        _write_contained(
            repo,
            f"_plans/{slug}/spec.json",
            json.dumps({
                "title": str(plan["title"]),
                "status": str(plan.get("status", "in_progress")),
                "categories": [{
                    "name": "Active Plan",
                    "items": [{
                        "id": str(plan["item_id"]),
                        "title": f"{plan['item_title']} ({cov_id})",
                        "covers_issues": [cov_id],
                        "touches": list(plan.get("touches", [])),
                    }],
                }],
            }),
        )

    _git_cmd(repo, "init", "-b", "main")
    _git_cmd(repo, "add", ".")
    _git_cmd(repo, "commit", "-m", f"eval fixture {case['id']}")
    return repo


def build_eval_catalog(*, include_openai: bool = True) -> rm.ModelCatalog:
    if include_openai:
        codex = rcd.CodexDiscovery(
            client_installed=True,
            ok=True,
            error=None,
            models=(
                rcd.DiscoveredCodexModel(
                    slug="gpt-6.2-sol",
                    display_name="GPT-6.2-Sol",
                    default_reasoning_level="high",
                    wire_levels=("low", "medium", "high"),
                    excluded_modes=("ultra",),
                    visibility="list",
                    supported_in_api=True,
                    priority=1,
                ),
            ),
        )
    else:
        codex = rcd.CodexDiscovery(
            client_installed=False,
            ok=False,
            error="provider_excluded_by_policy",
            models=(),
        )
    agy = rcd.AgyDiscovery(client_installed=False, ok=False, timed_out=False, error="not_installed", models=())
    claude = rcd.ClaudeDiscovery(
        client_installed=True,
        ok=True,
        error=None,
        wire_levels=("low", "medium", "high"),
    )
    glm = rcd.GlmProfile(configured=False, config_dir=None, token_to_wire={}, fixed_effort=None, source="disabled")
    return rm.build_catalog(
        routing_text=EVAL_ROUTING_FIXTURE,
        codex_discovery=codex,
        agy_discovery=agy,
        claude_discovery=claude,
        glm_profile=glm,
        explicit_local_config=True,
    )


def build_trusted_policy(policy_dir: Path, target_root: Path, *, allow_openai: bool) -> rpp.TrustedPolicy:
    policy_dir.mkdir(parents=True, exist_ok=True)
    routing_file = policy_dir / "model-routing.yaml"
    opt_block = ""
    if allow_openai:
        opt_block = (
            "    egress_opt_ins:\n"
            f"      - repo_path: \"{os.path.realpath(str(target_root))}\"\n"
            "        expires: \"2099-12-31\"\n"
        )
    routing_file.write_text(  # single-writer: isolated temp fixture
        "version: \"2.9.0\"\n"
        "codex_peer:\n"
        "  data_sensitivity_guard:\n"
        "    enabled: true\n"
        "    deny_terms:\n"
        "      - client-confidential\n"
        + opt_block,
        encoding="utf-8",
    )
    return rpp.load_trusted_policy(routing_file, target_root=target_root)


def make_queue_stub(stub_dir: Path, name: str, queue: list[dict[str, Any]]) -> tuple[Path, Path]:
    stub_root = stub_dir.resolve()
    stub_root.mkdir(parents=True, exist_ok=True)
    queue_path = (stub_root / f"{name}.queue.json").resolve()
    record_path = (stub_root / f"{name}.records.json").resolve()
    exe_path = (stub_root / name).resolve()
    if not (queue_path.is_relative_to(stub_root) and exe_path.is_relative_to(stub_root)):
        raise ValueError("stub path containment check failed")
    queue_path.write_text(json.dumps(queue), encoding="utf-8")  # single-writer: isolated temp fixture; path-contained: checked above
    code = f"#!{sys.executable}\n" + _QUEUE_STUB_BODY.format(
        queue_path=str(queue_path),
        record_path=str(record_path),
    )
    exe_path.write_text(code, encoding="utf-8")  # single-writer: isolated temp fixture; path-contained: checked above
    os.chmod(exe_path, 0o700)
    return exe_path, record_path


def claude_stub_spec(reply: Mapping[str, Any], model_id: str, level: str) -> dict[str, Any]:
    if str(reply.get("status", "completed")) != "completed":
        return {
            "exit_code": int(reply.get("exit_code", 1)),
            "stderr_text": str(reply.get("stderr_text", "provider error")),
            "stdout_text": "",
        }
    envelope: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "model": model_id,
        "effort": level,
        "structured_output": reply["payload"],
    }
    if reply.get("cost_usd") is not None:
        envelope["total_cost_usd"] = float(reply["cost_usd"])
    return {"exit_code": 0, "stdout_text": json.dumps(envelope)}


def codex_stub_spec(reply: Mapping[str, Any], model_id: str, level: str) -> dict[str, Any]:
    if str(reply.get("status", "completed")) != "completed":
        return {
            "exit_code": int(reply.get("exit_code", 1)),
            "stderr_text": str(reply.get("stderr_text", "provider error")),
            "stdout_text": "",
        }
    events = "\n".join([
        json.dumps({"type": "session.started", "model": model_id, "reasoning_effort": level}),
        json.dumps({"type": "turn.completed", "model": model_id, "reasoning_effort": level}),
    ]) + "\n"
    return {
        "exit_code": 0,
        "stdout_text": events,
        "write_last_message": json.dumps(reply["payload"]),
    }
