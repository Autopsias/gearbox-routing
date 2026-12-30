"""Focused regression tests for all 10 land adversarial-review round-2 and llm-review-high findings."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import textwrap
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import _review_findings_fixture as fx  # noqa: E402
import repo_inventory as rinv  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_types as rct  # noqa: E402
import review_findings as rf  # noqa: E402
import review_findings_validate as rfv  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_run as rr  # noqa: E402
import review_run_isolation as rri  # noqa: E402
import review_run_types as rrt  # noqa: E402
import review_selection as rs  # noqa: E402


def _make_minimal_selection(catalog: rm.ModelCatalog) -> rs.SelectionOutcome:
    return rs.run_selection_flow(catalog, interactive=False)


def _write_isolated_host_stub(stubs_dir: Path) -> Path:
    stubs_dir.mkdir(parents=True, exist_ok=True)
    exe = stubs_dir / "iso-host-stub"
    payload = json.dumps(rcf.VALID_REVIEW_PAYLOAD)
    body = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys
        model = "current-session"
        level = None
        for i, a in enumerate(sys.argv):
            if a == "--model" and i + 1 < len(sys.argv):
                model = sys.argv[i + 1]
            if a == "--thinking-level" and i + 1 < len(sys.argv):
                level = sys.argv[i + 1]
        print(json.dumps({{
            "status": "completed", "model": model, "thinking_level": level,
            "structured_output": json.loads({payload!r}),
        }}))
        """
    )
    exe.write_text(body, encoding="utf-8")
    os.chmod(exe, 0o700)
    return exe


def test_r2_01_inventory_and_packet_reject_escaping_symlinks(tmp_path: Path) -> None:
    """Finding 1: escaping symlinks (task files, workflow dirs, context files) are never read."""
    outside = tmp_path / "outside"
    (outside / "workflows").mkdir(parents=True)
    (outside / "Makefile").write_text("test:\n\tpytest external_secret_task.py\n", encoding="utf-8")
    (outside / "workflows" / "ci.yml").write_text("steps:\n  - run: pytest external_secret_wf.py\n", encoding="utf-8")
    (outside / "AGENTS.md").write_text("# Secret\nUses Claude Fable and Gemini Neon.\n", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".github").mkdir(parents=True)
    (repo / "app.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "Makefile").symlink_to(outside / "Makefile")
    (repo / ".github" / "workflows").symlink_to(outside / "workflows")
    (repo / "AGENTS.md").symlink_to(outside / "AGENTS.md")

    inv = rinv.scan_repo(repo)
    assert inv["ci_and_hooks"]["extracted_commands"] == []
    assert inv["ci_and_hooks"]["workflows"] == []
    assert "fable" not in inv["model_references"]
    assert "neon" not in inv["model_references"]

    catalog = rm.build_catalog(
        codex_discovery=rcd.CodexDiscovery(False, False, "absent", ()),
        agy_discovery=rcd.AgyDiscovery(False, False, False, "absent", ()),
        claude_discovery=rcd.ClaudeDiscovery(False, False, "absent", ()),
        glm_profile=rcd.GlmProfile(False, None, {}, None, "absent"),
        unattended=True,
    )
    sel = _make_minimal_selection(catalog)
    pkt = rp.build_evidence_packet(repo, sel, trust_mode="untrusted")
    assert pkt.checks == ()
    payload_text = rp.serialize_packet_for_reviewer(pkt, pkt.recipients[0]).decode("utf-8")
    assert "external_secret_task.py" not in payload_text
    assert "external_secret_wf.py" not in payload_text

    # Positive control: a real in-repo Makefile still extracts its command
    ctrl = tmp_path / "ctrl_repo"
    ctrl.mkdir()
    (ctrl / "Makefile").write_text("test:\n\tpytest tests/test_ok.py\n", encoding="utf-8")
    ctrl_inv = rinv.scan_repo(ctrl)
    assert any("pytest tests/test_ok.py" in c["command"] for c in ctrl_inv["ci_and_hooks"]["extracted_commands"])


def test_r2_02_synthesis_rejects_tampered_packet_and_snapshot_under_stale_digest(tmp_path: Path) -> None:
    """Finding 2: tampered saved packet or snapshot keeping original digest is rejected."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Makefile").write_text("test:\n\tpytest tests/test_app.py\n", encoding="utf-8")
    (repo / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")

    catalog = rm.build_catalog(
        codex_discovery=rcd.CodexDiscovery(False, False, "absent", ()),
        agy_discovery=rcd.AgyDiscovery(False, False, False, "absent", ()),
        claude_discovery=rcd.ClaudeDiscovery(False, False, "absent", ()),
        glm_profile=rcd.GlmProfile(False, None, {}, None, "absent"),
        unattended=True,
    )
    sel = _make_minimal_selection(catalog)
    pkt = rp.build_evidence_packet(repo, sel, trust_mode="untrusted")
    pkt_dict = json.loads(json.dumps(pkt.to_dict()))
    report = {
        "status": "completed",
        "packet_digest": pkt.packet_digest,
        "snapshot_digest": pkt.revision.snapshot_digest,
        "records": [{
            "position": 1, "destination_provider": "current_session", "canonical_model_id": "current-session",
            "client": "host",
            "result": {
                "requested_model": "current-session", "status": "completed",
                "review_payload": {
                    "summary": "Clean review.",
                    "dimensions_covered": ["Code quality"],
                    "findings": [],
                },
            },
        }],
        "missing_reviews": [],
    }
    # Untouched real packet passes digest recalculation
    ok = rf.synthesize_findings(repo, pkt_dict, report)
    assert ok.packet_digest == pkt.packet_digest

    # Tamper a check from skipped_untrusted -> passed while keeping the stored packet_digest
    tampered_check = json.loads(json.dumps(pkt_dict))
    assert tampered_check["checks"] and tampered_check["checks"][0]["status"] == "skipped_untrusted"
    tampered_check["checks"][0]["status"] = "passed"
    tampered_check["checks"][0]["executed_tests"] = 1
    with pytest.raises(ValueError, match="packet_digest_mismatch"):
        rf.synthesize_findings(repo, tampered_check, report)

    # Tamper a revision field while keeping stored snapshot_digest and packet_digest
    tampered_snap = json.loads(json.dumps(pkt_dict))
    tampered_snap["revision"]["dirty"] = True
    with pytest.raises(ValueError, match="snapshot_digest_mismatch"):
        rf.synthesize_findings(repo, tampered_snap, report)

    # Stripping digest inputs (root_dev_ino / max_files) cannot bypass recalculation
    stripped = json.loads(json.dumps(pkt_dict))
    del stripped["max_files"]
    with pytest.raises(ValueError, match="packet_digest_mismatch"):
        rf.synthesize_findings(repo, stripped, report)


def test_r2_03_cli_forwards_discovered_glm_profile_to_run_review(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """Finding 3: CLI forwards the discovered GLM profile into run_review."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    assert catalog.glm_profile == glm_prof

    captured: dict[str, Any] = {}

    def _fake_run_review(target_root: Any, **kwargs: Any) -> rr.ReviewRunReport:
        captured["target_root"] = target_root
        captured.update(kwargs)
        return rrt.not_started_report(kwargs["selection"], kwargs["trust_mode"])

    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: catalog)
    monkeypatch.setattr(rr, "run_review", _fake_run_review)
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["2", "glm-5.4", "high", "1"]))

    rr.main([str(repo), "--format", "json"])
    _ = capsys.readouterr()
    assert captured.get("glm_profile") == glm_prof


def test_r2_03b_cli_end_to_end_glm_review_completes(tmp_path: Path) -> None:
    """Finding 3 (E2E CLI): selecting GLM through review_run.py completes without glm_profile_unconfigured."""
    import subprocess

    home = tmp_path / "home"
    glm_dir = home / ".claude-glm"
    glm_dir.mkdir(parents=True)
    (glm_dir / "glm-models.json").write_text(
        json.dumps({"models": {"opus": "glm-5.4", "sonnet": "glm-5.3-flash"}}),
        encoding="utf-8",
    )
    repo = rcf.make_sample_repo(tmp_path)
    routing = home / ".claude" / "model-routing.yaml"
    routing.parent.mkdir(parents=True, exist_ok=True)
    routing.write_text(
        textwrap.dedent(
            f"""\
            version: "2.9.0"
            active_provider: anthropic
            codex_peer:
              data_sensitivity_guard:
                enabled: true
                egress_opt_ins:
                  - repo_path: "{os.path.realpath(str(repo))}"
                    expires: "2099-12-31"
            providers:
              zai:
                calibration: {{ status: researched, research_ref: "local-test-profile" }}
                models: {{ frontier_reasoner: glm-5.4 }}
                effort:
                  control: effort
                  map: {{ frontier_reasoner: {{ light: low, standard: medium, thorough: high }} }}
                escalation:
                  effort_ladder: {{ frontier_reasoner: [low, medium, high] }}
            """
        ),
        encoding="utf-8",
    )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    payload_json = json.dumps(rcf.VALID_REVIEW_PAYLOAD)
    (fake_bin / "gitleaks").write_text(f"#!{sys.executable}\nraise SystemExit(0)\n", encoding="utf-8")
    os.chmod(fake_bin / "gitleaks", 0o700)
    (fake_bin / "claude").write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            f"""\
            import json, os, sys
            if "--help" in sys.argv:
                print("  --effort <level>  Effort (low, medium, high)")
                raise SystemExit(0)
            model = os.environ.get("ANTHROPIC_DEFAULT_OPUS_MODEL", "glm-5.4")
            effort = os.environ.get("CLAUDE_CODE_EFFORT_LEVEL", "high")
            print(json.dumps({{
                "type": "result", "subtype": "success", "is_error": False,
                "model": model, "output_config": {{"effort": effort}},
                "total_cost_usd": 0.01, "structured_output": json.loads({payload_json!r}),
            }}))
            """
        ),
        encoding="utf-8",
    )
    os.chmod(fake_bin / "claude", 0o700)
    py_dir = str(Path(sys.executable).resolve().parent)
    work = tmp_path / "work"
    work.mkdir()
    (home / "tmp").mkdir(exist_ok=True)
    env = {
        "HOME": str(home),
        "PATH": os.pathsep.join([str(fake_bin), py_dir, "/usr/bin", "/bin"]),
        "TMPDIR": str(home / "tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        [sys.executable, str(_SCRIPTS_DIR / "review_run.py"), str(repo), "--routing", str(routing), "--format", "json"],
        input="2\nglm-5.4\nhigh\n1\n",
        env=env, cwd=str(work), capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    data = json.loads(proc.stdout[proc.stdout.find("{"):])
    assert data["status"] == "completed", data
    assert data["completed_count"] == 1
    assert data["records"][0]["destination_provider"] == "zai"
    assert data["records"][0]["result"]["status"] == "completed"


def test_r2_04_missing_evidence_and_coverage_gaps_prevent_strong_rating(tmp_path: Path) -> None:
    """Finding 4: truncated/untrusted packet preserves gaps and never issues Strong ratings."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for idx in range(6):
        (repo / f"mod_{idx}.py").write_text(("x = 1\n" * 40), encoding="utf-8")

    catalog = rm.build_catalog(
        codex_discovery=rcd.CodexDiscovery(False, False, "absent", ()),
        agy_discovery=rcd.AgyDiscovery(False, False, False, "absent", ()),
        claude_discovery=rcd.ClaudeDiscovery(False, False, "absent", ()),
        glm_profile=rcd.GlmProfile(False, None, {}, None, "absent"),
        unattended=True,
    )
    sel = _make_minimal_selection(catalog)
    pkt = rp.build_evidence_packet(repo, sel, trust_mode="untrusted", max_file_bytes=20)
    assert len(pkt.truncations) == 6
    all_dims = [d.name for d in pkt.dimensions]
    report = {
        "status": "completed",
        "packet_digest": pkt.packet_digest,
        "snapshot_digest": pkt.revision.snapshot_digest,
        "records": [{
            "position": 1, "destination_provider": "current_session", "canonical_model_id": "current-session",
            "client": "host",
            "result": {
                "requested_model": "current-session", "status": "completed",
                "review_payload": {
                    "summary": "Reviewed all dimensions.",
                    "dimensions_covered": all_dims,
                    "findings": [],
                },
            },
        }],
        "missing_reviews": [],
    }
    handoff = rf.synthesize_findings(repo, pkt.to_dict(), report)
    gap_sources = {g.source for g in handoff.coverage_gaps}
    assert "packet_truncation" in gap_sources
    assert "unavailable_proof" in gap_sources
    assert "packet_dimension" in gap_sources
    assert all(row["rating"] != "Strong" for row in handoff.scorecard)
    assert all(row["rating"] == "Partial" for row in handoff.scorecard)

    # Positive control: clean packet with no omissions/truncations/failures + verified E1 dimension CAN earn Strong
    clean_base = tmp_path / "clean"
    clean_base.mkdir()
    repo2, _wt2, head2 = fx.make_source_repo(clean_base)
    clean_pkt, clean_rep = fx.build_packet_and_report(repo2, head2, tmp_path / "m")
    clean_pkt["areas"] = [{"area": "src", "included_files": 3, "omitted_files": 0}]
    clean_pkt["omissions"] = []
    clean_pkt["truncations"] = []
    clean_pkt["unavailable_proof"] = []
    clean_pkt["checks"] = [{"name": "unit", "command": "pytest -q", "status": "passed", "dimensions": ["code_quality"]}]
    clean_pkt["dimensions"] = [{
        "id": "code_quality", "name": "Code quality", "evidence_tier": "E1",
        "coverage_status": "covered", "evidence_sources": ["host_check_results"], "gaps": [],
    }]
    clean_rep["records"] = [clean_rep["records"][0]]
    clean_rep["missing_reviews"] = []
    clean_rep["status"] = "completed"
    clean_rep["records"][0]["result"]["review_payload"] = {
        "summary": "Verified code quality with passing tests.",
        "dimensions_covered": ["Code quality"],
        "findings": [],
    }
    fx.seal_packet(clean_pkt, clean_rep)
    h_clean = rf.synthesize_findings(repo2, clean_pkt, clean_rep)
    by_id = {row["dimension_id"]: row for row in h_clean.scorecard}
    assert by_id["code_quality"]["rating"] == "Strong"
    assert by_id["code_quality"]["evidence_level"] == "E1"


def test_r2_05_client_and_synthesis_finding_contracts_align_paths_and_stance(tmp_path: Path) -> None:
    """Finding 5: client and synthesis both require non-empty paths and accept stance='no_defect'."""
    repo, _wt, head = fx.make_source_repo(tmp_path)
    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")

    # Missing paths rejected by client validator AND synthesis
    no_paths = {
        "summary": "Missing citation test.",
        "dimensions_covered": ["Code quality"],
        "findings": [{
            "id": "F-NOPATH", "severity": "critical", "dimension": "Code quality",
            "title": "Critical without path", "evidence": "No path cited", "recommendation": "Cite path.",
        }],
    }
    valid_np, err_np = rct.validate_review_payload(no_paths)
    assert valid_np is None and err_np is not None and "paths" in err_np
    _, syn_loc_err = rfv.validate_cited_locations(no_paths["findings"][0], repo, {})
    assert syn_loc_err == "missing_cited_location"

    # Invalid stance rejected by both
    bad_stance = {
        "summary": "Bad stance test.",
        "dimensions_covered": ["Code quality"],
        "findings": [{
            "id": "F-BADST", "severity": "low", "dimension": "Code quality",
            "title": "Bad stance", "evidence": "src/auth.py:6", "recommendation": "Fix.",
            "paths": ["src/auth.py:6"], "stance": "maybe",
        }],
    }
    valid_bs, err_bs = rct.validate_review_payload(bad_stance)
    assert valid_bs is None and err_bs is not None and "stance" in err_bs
    ok_syn_bs, err_syn_bs = rfv.validate_finding_shape(bad_stance["findings"][0])
    assert ok_syn_bs is False and err_syn_bs is not None and "invalid_stance" in err_syn_bs

    # Opposing defect + no_defect findings survive client validation AND enter synthesis dispute resolution
    r1_payload = {
        "summary": "Reviewer 1 flagged safe_hash.",
        "dimensions_covered": ["Code quality"],
        "findings": [{
            "id": "F-D1", "severity": "low", "dimension": "Code quality",
            "title": "safe_hash returns length", "cause": "weak hash", "behavior": "returns length",
            "stance": "defect", "evidence": "src/auth.py:6 returns str(len(value)).",
            "recommendation": "Use sha256.", "paths": ["src/auth.py:6"],
        }],
    }
    r2_payload = {
        "summary": "Reviewer 2 confirmed safe_hash is intentional.",
        "dimensions_covered": ["Code quality"],
        "findings": [{
            "id": "F-D2", "severity": "low", "dimension": "Code quality",
            "title": "safe_hash is intentional helper", "cause": "weak hash", "behavior": "returns length",
            "stance": "no_defect", "evidence": "src/auth.py:6 is non-cryptographic.",
            "recommendation": "Keep helper.", "paths": ["src/auth.py:6"],
        }],
    }
    p1, e1 = rct.validate_review_payload(r1_payload)
    p2, e2 = rct.validate_review_payload(r2_payload)
    assert p1 is not None and e1 is None
    assert p2 is not None and e2 is None

    rep["records"][0]["result"]["review_payload"] = p1
    rep["records"][1]["result"]["review_payload"] = p2
    handoff = rf.synthesize_findings(repo, packet, rep)
    assert handoff.rejected_claims == ()
    assert len(handoff.open_questions) == 1
    stances = {c["stance"] for c in handoff.open_questions[0].conflicting_claims}
    assert stances == {"defect", "no_defect"}


def test_r2_06_custom_menu_current_only_selection_triggers_host_handoff(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """Finding 6: choosing only the current model via the custom menu yields host_handoff."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    outcome = rs.run_selection_flow(
        catalog, interactive=True, responder=rs.ScriptedResponder(["2", "current", "1", "1"])
    )
    assert outcome.confirmed is True
    assert outcome.mode == "individual"
    assert rrt.is_current_only_selection(outcome) is True
    assert rrt.classify_run_roles(outcome) == ("current_only", "reviewer_and_coordinator")

    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: catalog)
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["2", "current", "1", "1"]))
    rc_code = rr.main([str(repo), "--format", "json"])
    out = json.loads(capsys.readouterr().out)
    assert rc_code == 0
    assert out["status"] == rr.RUN_STATUS_HOST_HANDOFF
    assert out["execution_mode"] == "current_only"


def test_r2_07_public_run_review_clients_enforces_isolation_in_mixed_selections(tmp_path: Path) -> None:
    """Finding 7: run_review_clients never invokes an in-process host callback in mixed selections."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    leveled_host = replace(
        catalog.current_session,
        eligible_levels=("medium", "high"), wire_levels=("medium", "high"),
        policy_levels=("medium", "high"), native_default="medium",
    )
    catalog = replace(catalog, current_session=leveled_host)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [leveled_host, claude_e], "high", mode="individual")
    stubs_dir = tmp_path / "stubs"
    claude_exe, _ = rcf.make_recording_stub(
        stubs_dir, "claude",
        {
            "stdout_text": json.dumps({
                "type": "result", "subtype": "success", "is_error": False,
                "model": "claude-opus-5-5", "output_config": {"effort": "high"},
                "structured_output": rcf.VALID_REVIEW_PAYLOAD,
            }),
            "exit_code": 0,
        },
    )
    exes = rc.ClientExecutables(claude=str(claude_exe), allow_explicit_paths=True)

    callback_calls = [0]

    def _forbidden_host_handler(_rec: Any, _pkt: bytes) -> dict[str, Any]:
        callback_calls[0] += 1
        return {"status": "completed", "model": leveled_host.canonical_model_id, "structured_output": rcf.VALID_REVIEW_PAYLOAD}

    host_cfg = rc.HostSessionConfig(
        can_change_level=True, active_model_id=leveled_host.canonical_model_id,
        active_thinking_level="high", handler=_forbidden_host_handler,
    )
    rep_refused = rc.run_review_clients(
        sel, packet, catalog, policy, executables=exes, host_session=host_cfg,
    )
    assert callback_calls[0] == 0
    assert rep_refused.results[0].status == rc.STATUS_REFUSED
    assert "isolated_host_session_required" in (rep_refused.results[0].error or "")
    assert rep_refused.results[1].status == rc.STATUS_COMPLETED

    # Supplying an IsolatedHostSession executes the host reviewer in a fresh subprocess, never the callback
    iso_exe = _write_isolated_host_stub(stubs_dir)
    rep_iso = rc.run_review_clients(
        sel, packet, catalog, policy, executables=exes, host_session=host_cfg,
        isolated_host_session=rri.IsolatedHostSession("iso-mixed-1", str(iso_exe), allow_explicit_path=True),
    )
    assert callback_calls[0] == 0
    assert rep_iso.results[0].status == rc.STATUS_COMPLETED
    assert rep_iso.results[1].status == rc.STATUS_COMPLETED


def test_r2_08_findings_in_source_file_over_1_mib_verified_via_streaming(tmp_path: Path) -> None:
    """Finding 8: findings citing lines in a > 1 MiB source file are verified via streaming."""
    repo, _wt, _head = fx.make_source_repo(tmp_path)
    big_file = repo / "src" / "large.py"
    prefix_lines = [f"# padding line {i:05d} " + ("a" * 60) + "\n" for i in range(1, 15_000)]
    target_line = "SECRET_BUG = 'bad_token_marker'\n"
    suffix_lines = [f"# tail line {i:05d} " + ("b" * 60) + "\n" for i in range(15_001, 18_001)]
    big_content = "".join(prefix_lines) + target_line + "".join(suffix_lines)
    big_bytes = big_content.encode("utf-8")
    assert len(big_bytes) > 1_048_576
    big_file.write_bytes(big_bytes)
    fx.git_cmd(repo, "add", "src/large.py")
    fx.git_cmd(repo, "commit", "-m", "add >1MiB source file")
    head = fx.git_cmd(repo, "rev-parse", "HEAD")

    packet, rep = fx.build_packet_and_report(repo, head, tmp_path / "m")
    big_sha = hashlib.sha256(big_bytes).hexdigest()
    packet["files"].append({"rel_path": "src/large.py", "sha256": big_sha})
    packet["revision"]["file_hashes"]["src/large.py"] = big_sha
    packet["revision"]["observed_relpaths"] = sorted(packet["revision"]["file_hashes"])
    fx.seal_packet(packet, rep)

    rep["records"][0]["result"]["review_payload"] = {
        "summary": "Found defect in >1 MiB file.",
        "dimensions_covered": ["Robustness"],
        "findings": [
            {
                "id": "F-BIG-OK", "severity": "high", "dimension": "Robustness",
                "title": "Hardcoded marker in large.py", "cause": "hardcoded marker",
                "behavior": "embeds bad token", "evidence": "src/large.py:15000 sets SECRET_BUG.",
                "claimed_snippet": "SECRET_BUG = 'bad_token_marker'",
                "recommendation": "Load token from config.", "paths": ["src/large.py:15000"],
            },
            {
                "id": "F-BIG-OOB", "severity": "low", "dimension": "Robustness",
                "title": "Past EOF line in large.py", "cause": "oob", "behavior": "oob",
                "evidence": "src/large.py:999999", "recommendation": "Fix.",
                "paths": ["src/large.py:999999"],
            },
            {
                "id": "F-BIG-BADSNIP", "severity": "low", "dimension": "Robustness",
                "title": "Wrong snippet in large.py", "cause": "bad snip", "behavior": "bad snip",
                "evidence": "src/large.py:15000", "claimed_snippet": "NONEXISTENT_TOKEN_XYZ",
                "recommendation": "Fix.", "paths": ["src/large.py:15000"],
            },
        ],
    }
    rep["records"][1]["result"]["review_payload"]["findings"] = []

    def _confirm_big(_f: Any, _r: Path, _c: Any) -> rf.SourceVerdict:
        return rf.SourceVerdict(status="confirmed", evidence_level="E0", detail="verified", verified_by="source_inspection")

    handoff = rf.synthesize_findings(repo, packet, rep, source_verifier=_confirm_big)
    assert [i.title for i in handoff.issues] == ["Hardcoded marker in large.py"]
    rej = {r.raw_finding_id: r for r in handoff.rejected_claims}
    assert "F-BIG-OK" not in rej
    assert rej["F-BIG-OOB"].reason == "invalid_or_oob_location"
    assert "line_out_of_range" in rej["F-BIG-OOB"].detail
    assert rej["F-BIG-BADSNIP"].reason == "source_disproved"


def test_r2_09_empty_dimensions_covered_rejected_as_malformed(tmp_path: Path) -> None:
    """Finding 9: response with empty dimensions_covered is rejected, never completed."""
    empty_dims = {"summary": "No review performed", "dimensions_covered": [], "findings": []}
    valid, err = rct.validate_review_payload(empty_dims)
    assert valid is None
    assert err is not None and "dimensions_covered" in err

    ok_syn, err_syn = rfv.validate_payload_shape(empty_dims)
    assert ok_syn is False and err_syn == "invalid_dimensions_covered"

    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [claude_e], "high")
    claude_exe, _ = rcf.make_recording_stub(
        tmp_path / "stubs", "claude",
        {
            "stdout_text": json.dumps({
                "type": "result", "subtype": "success", "is_error": False,
                "model": "claude-opus-5-5", "output_config": {"effort": "high"},
                "structured_output": empty_dims,
            }),
            "exit_code": 0,
        },
    )
    exes = rc.ClientExecutables(claude=str(claude_exe), allow_explicit_paths=True)
    rep = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    assert rep.results[0].status == rc.STATUS_MALFORMED
    assert "dimensions_covered" in (rep.results[0].error or "")


def test_r2_10_malformed_discovery_json_huge_int_falls_back_to_current_model() -> None:
    """Finding 10: a 5,000-digit integer in discovery JSON degrades cleanly to current_session."""
    huge_json = '{"models": [' + ("9" * 5000) + "]}"

    def _huge_runner(_argv: list[str], _cwd: str, _timeout: float) -> tuple[int, str, str]:
        return 0, huge_json, ""

    disc = rcd.discover_codex_models(runner=_huge_runner)
    assert disc.client_installed is True
    assert disc.ok is False
    assert disc.error == "codex debug models returned invalid JSON"
    assert disc.models == ()

    catalog = rm.build_catalog(
        codex_discovery=disc,
        agy_discovery=rcd.AgyDiscovery(False, False, False, "absent", ()),
        claude_discovery=rcd.ClaudeDiscovery(False, False, "absent", ()),
        glm_profile=rcd.GlmProfile(False, None, {}, None, "absent"),
        unattended=True,
    )
    assert catalog.current_session.status == rm.STATUS_SELECTABLE
    assert catalog.discovery_meta["codex_ok"] is False
