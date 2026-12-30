"""Shared test fixtures and local recording executable builder for test_review_clients.py."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import textwrap
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_models_fixture as rmf  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_policy as rpp  # noqa: E402
import review_selection as rs  # noqa: E402

VALID_REVIEW_PAYLOAD: dict[str, Any] = {
    "summary": "Clean review with one concrete finding.",
    "dimensions_covered": ["architecture", "testing", "security"],
    "findings": [
        {
            "id": "F-001",
            "severity": "medium",
            "dimension": "testing",
            "title": "Add boundary check",
            "evidence": "app/main.py handles empty input without explicit check",
            "recommendation": "Validate non-empty input before processing.",
            "paths": ["app/main.py"],
        }
    ],
}

_STUB_BODY = textwrap.dedent(
    """\
    import json, os, stat, sys, time
    from pathlib import Path

    record_path = Path({record_path!r})
    spec_path = Path({spec_path!r})
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    stdin_bytes = sys.stdin.buffer.read()

    cwd = os.getcwd()
    cwd_mode = stat.S_IMODE(os.stat(cwd).st_mode)
    pkt_file = Path(cwd) / "packet.json"
    pkt_mode = stat.S_IMODE(os.stat(pkt_file).st_mode) if pkt_file.exists() else None
    cwd_writable = os.access(cwd, os.W_OK)

    entry = {{
        "argv": sys.argv,
        "cwd": cwd,
        "cwd_mode": oct(cwd_mode),
        "cwd_writable": cwd_writable,
        "packet_exists": pkt_file.exists(),
        "packet_mode": oct(pkt_mode) if pkt_mode is not None else None,
        "stdin_len": len(stdin_bytes),
        "stdin_sha256": __import__("hashlib").sha256(stdin_bytes).hexdigest(),
        "env_effort": os.environ.get("CLAUDE_CODE_EFFORT_LEVEL"),
        "env_claude_config_dir": os.environ.get("CLAUDE_CONFIG_DIR"),
        "env_codex_home": os.environ.get("CODEX_HOME"),
        "env_anthropic_default_opus": os.environ.get("ANTHROPIC_DEFAULT_OPUS_MODEL"),
        "env_anthropic_default_sonnet": os.environ.get("ANTHROPIC_DEFAULT_SONNET_MODEL"),
        "env_anthropic_default_haiku": os.environ.get("ANTHROPIC_DEFAULT_HAIKU_MODEL"),
    }}
    existing = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else []
    existing.append(entry)
    record_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")

    sleep_s = float(spec.get("sleep_seconds", 0.0))
    if sleep_s > 0:
        time.sleep(sleep_s)

    if spec.get("write_last_message"):
        for idx, arg in enumerate(sys.argv):
            if arg == "-o" and idx + 1 < len(sys.argv):
                Path(sys.argv[idx + 1]).write_text(spec["write_last_message"], encoding="utf-8")

    if spec.get("stdout_repeat_bytes"):
        sys.stdout.buffer.write(b"x" * int(spec["stdout_repeat_bytes"]))
        sys.stdout.buffer.flush()
    elif spec.get("stdout_text") is not None:
        sys.stdout.write(spec["stdout_text"])
        sys.stdout.flush()

    if spec.get("stderr_text"):
        sys.stderr.write(spec["stderr_text"])
        sys.stderr.flush()

    raise SystemExit(int(spec.get("exit_code", 0)))
    """
)


def make_recording_stub(
    stub_dir: Path,
    name: str,
    spec: dict[str, Any],
) -> tuple[Path, Path]:
    """Write an executable Python recording stub outside target_root."""
    stub_dir.mkdir(parents=True, exist_ok=True)
    record_path = stub_dir / f"{name}.records.json"
    spec_path = stub_dir / f"{name}.spec.json"
    stub_root = stub_dir.resolve()
    spec_path = (stub_root / f"{name}.spec.json").resolve()
    exe_path = (stub_root / name).resolve()
    assert spec_path.is_relative_to(stub_root) and exe_path.is_relative_to(stub_root)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")  # single-writer: test fixture tmp_path
    code = f"#!{sys.executable}\n" + _STUB_BODY.format(
        record_path=str(record_path),
        spec_path=str(spec_path),
    )
    exe_path.write_text(code, encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(exe_path, 0o700)
    return exe_path, record_path


def read_records(record_path: Path) -> list[dict[str, Any]]:
    if not record_path.exists():
        return []
    try:
        return list(json.loads(record_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def make_sample_repo(base_dir: Path) -> Path:
    repo = base_dir / "sample-repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "main.py").write_text(  # single-writer: test fixture tmp_path
        "def greet(name: str) -> str:\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Sample Repo\n", encoding="utf-8")  # single-writer: test fixture tmp_path
    return repo


def make_trusted_policy(
    policy_dir: Path,
    target_root: Path,
    *,
    allow_openai: bool = True,
) -> rpp.TrustedPolicy:
    policy_dir.mkdir(parents=True, exist_ok=True)
    routing_file = policy_dir / "model-routing.yaml"
    opt_block = ""
    if allow_openai:
        opt_block = (
            "    egress_opt_ins:\n"
            f"      - repo_path: \"{os.path.realpath(str(target_root))}\"\n"
            "        expires: \"2099-12-31\"\n"
        )
    routing_file.write_text(  # single-writer: test fixture tmp_path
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


def make_glm_profile(base_dir: Path, *, fixed_effort: str | None = None) -> tuple[rcd.GlmProfile, Path]:
    glm_dir = base_dir / ".claude-glm"
    glm_dir.mkdir(parents=True, exist_ok=True)
    settings_path = glm_dir / "settings.json"
    settings_path.write_text(  # single-writer: test fixture tmp_path
        json.dumps(
            {
                "env": {
                    "CLAUDE_CODE_EFFORT_LEVEL": "max",
                    "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.4",
                },
                "model": "opus",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    glm_models_path = glm_dir / "glm-models.json"
    glm_models_payload: dict[str, Any] = {
        "models": {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"},
    }
    if fixed_effort is not None:
        glm_models_payload["fixed_effort"] = fixed_effort
    glm_models_path.write_text(  # single-writer: test fixture tmp_path
        json.dumps(glm_models_payload, indent=2),
        encoding="utf-8",
    )
    prof = rcd.GlmProfile(
        configured=True,
        config_dir=str(glm_dir),
        token_to_wire={"opus": "glm-5.4", "sonnet": "glm-5.3-flash"},
        fixed_effort=fixed_effort,
        source="credential_free_glm_profile",
    )
    return prof, settings_path


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_test_catalog(
    glm_profile: rcd.GlmProfile,
    *,
    include_fixed_model: bool = False,
) -> rm.ModelCatalog:
    codex = rcd.CodexDiscovery(
        client_installed=True,
        ok=True,
        error=None,
        models=(
            rcd.DiscoveredCodexModel(
                slug="gpt-6.2-sol",
                display_name="GPT-6.2-Sol",
                default_reasoning_level="medium",
                wire_levels=("low", "medium", "high", "xhigh"),
                excluded_modes=("ultra",),
                visibility="list",
                supported_in_api=True,
                priority=1,
            ),
            rcd.DiscoveredCodexModel(
                slug="gpt-6.2-astra",
                display_name="GPT-6.2-Astra",
                default_reasoning_level="high",
                wire_levels=("medium", "high", "xhigh"),
                excluded_modes=("ultra",),
                visibility="list",
                supported_in_api=True,
                priority=2,
            ),
        ),
    )
    agy = rcd.AgyDiscovery(
        client_installed=True,
        ok=True,
        timed_out=False,
        error=None,
        models=(
            rcd.DiscoveredAgyModel(
                base_model_id="gemini-4-neon",
                display_name="Gemini 4 Neon",
                aliases=("gemini-4-neon-low", "gemini-4-neon-medium", "gemini-4-neon-high"),
                wire_levels=("low", "medium", "high"),
                excluded_modes=(),
            ),
        ),
    )
    claude = rcd.ClaudeDiscovery(
        client_installed=True,
        ok=True,
        error=None,
        wire_levels=("low", "medium", "high", "xhigh", "max"),
    )
    catalog = rm.build_catalog(
        routing_text=rmf.PUBLIC_ROUTING_FIXTURE,
        codex_discovery=codex,
        agy_discovery=agy,
        claude_discovery=claude,
        glm_profile=glm_profile,
        explicit_local_config=True,
    )
    if include_fixed_model:
        fixed_entry = rm.ModelEntry(
            destination_provider="openai",
            canonical_model_id="gpt-6.1-fixed",
            display_name="GPT-6.1 Fixed",
            client="codex",
            aliases=(),
            eligible_levels=("high",),
            wire_levels=("high",),
            policy_levels=("high",),
            excluded_modes=(),
            native_default="high",
            status=rm.STATUS_SELECTABLE,
            access_verified=True,
            availability_evidence="codex_debug_models",
            exclusion_reason=None,
            policy_rank=5,
            is_policy_recommended=False,
            is_fixed_level=True,
            account_boundary="openai:codex",
        )
        new_openai = (*catalog.providers.get("openai", ()), fixed_entry)
        providers = dict(catalog.providers)
        providers["openai"] = new_openai
        return rm.ModelCatalog(
            schema_version=catalog.schema_version,
            current_session=catalog.current_session,
            providers=providers,
            all_providers_recommendations=catalog.all_providers_recommendations,
            warnings=catalog.warnings,
            discovery_meta=catalog.discovery_meta,
        )
    return catalog


def make_selection_and_packet(
    repo: Path,
    entries: list[rm.ModelEntry],
    thinking_level: str | None,
    *,
    mode: str = "individual",
    preserves_host: bool = False,
    fresh_session_required: bool = False,
    confirmed: bool = True,
) -> tuple[rs.SelectionOutcome, rp.EvidencePacket]:
    reviewers = tuple(
        rs.FrozenReviewer(
            position=idx + 1,
            destination_provider=e.destination_provider,
            canonical_model_id=e.canonical_model_id,
            display_name=e.display_name,
            client=e.client,
            account_boundary=e.account_boundary,
            thinking_level=thinking_level,
            preserves_host_settings=preserves_host,
            is_fixed_level=e.is_fixed_level,
            is_policy_recommended=e.is_policy_recommended,
            access_verified=e.access_verified,
        )
        for idx, e in enumerate(entries)
    )
    sel_for_packet = rs.SelectionOutcome(
        status="confirmed",
        mode=mode,
        interactive=False,
        reviewers=reviewers,
        shared_thinking_level=thinking_level,
        preserves_host_settings=preserves_host,
        fresh_session_required=fresh_session_required,
        fresh_session_reason="changed level" if fresh_session_required else None,
        usage_implications=(),
        missing_capabilities=(),
        warnings=(),
        transcript=(),
    )
    packet = rp.build_evidence_packet(repo, sel_for_packet, trust_mode="untrusted")
    final_sel = sel_for_packet if confirmed else rs.SelectionOutcome(
        status="cancelled",
        mode=mode,
        interactive=False,
        reviewers=reviewers,
        shared_thinking_level=thinking_level,
        preserves_host_settings=preserves_host,
        fresh_session_required=fresh_session_required,
        fresh_session_reason=None,
        usage_implications=(),
        missing_capabilities=(),
        warnings=(),
        transcript=(),
    )
    return final_sel, packet
