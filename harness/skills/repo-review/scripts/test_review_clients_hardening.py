"""Hardening and negative-path tests for review_clients adapters and execution isolation."""
from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
import time
from dataclasses import replace
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_codex as rcco  # noqa: E402
import review_clients_exec as rce  # noqa: E402
import review_clients_types as rct  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_fs as rpf  # noqa: E402


def _make_stub_exes(
    tmp_path: Path,
    *,
    codex_spec: dict[str, object] | None = None,
    claude_spec: dict[str, object] | None = None,
    agy_spec: dict[str, object] | None = None,
) -> tuple[rc.ClientExecutables, dict[str, Path]]:
    stub_dir = tmp_path / "stubs"
    c_exe, c_rec = rcf.make_recording_stub(stub_dir, "codex-stub", codex_spec or {})
    cl_exe, cl_rec = rcf.make_recording_stub(stub_dir, "claude-stub", claude_spec or {})
    ag_exe, ag_rec = rcf.make_recording_stub(stub_dir, "agy-stub", agy_spec or {})
    exes = rc.ClientExecutables(
        codex=str(c_exe), claude=str(cl_exe), agy=str(ag_exe), allow_explicit_paths=True
    )
    return exes, {"codex": c_rec, "claude": cl_rec, "agy": ag_rec}


def test_glm_token_alias_mapped_to_different_model_refused(tmp_path: Path) -> None:
    """Matching token alias must NOT route when its mapped wire model differs from selection."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, settings_path = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    glm_e = catalog.get_entry("zai", "glm-5.4")
    assert glm_e is not None

    # Rewrite on-disk glm-models.json so token 'opus' maps to a different model ('glm-other')
    glm_models = settings_path.parent / "glm-models.json"
    glm_models.write_text(  # single-writer: test tmp_path
        json.dumps({"models": {"opus": "glm-other"}}),
        encoding="utf-8",
    )
    stale_prof = replace(glm_prof, token_to_wire={"opus": "glm-other"})
    sel, packet = rcf.make_selection_and_packet(repo, [glm_e], "high")
    exes, recs = _make_stub_exes(tmp_path)

    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=stale_prof)
    assert report.results[0].status == rc.STATUS_REFUSED
    assert report.results[0].process_started is False
    assert "glm_mapping_missing" in (report.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []


def test_missing_or_stale_profile_dirs_refused(tmp_path: Path) -> None:
    """Missing profile directories and deleted/stale glm-models.json must be refused."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, settings_path = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    glm_e = catalog.get_entry("zai", "glm-5.4")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert glm_e and claude_e

    exes, recs = _make_stub_exes(tmp_path)

    # 1. Non-existent GLM config_dir
    missing_glm = replace(glm_prof, config_dir=str(tmp_path / "does-not-exist"))
    sel_g, pkt_g = rcf.make_selection_and_packet(repo, [glm_e], "high")
    rep_missing = rc.run_review_clients(sel_g, pkt_g, catalog, policy, executables=exes, glm_profile=missing_glm)
    assert rep_missing.results[0].status == rc.STATUS_REFUSED
    assert "does not exist" in (rep_missing.results[0].error or "")

    # 2. Deleted glm-models.json (stale profile on disk)
    (settings_path.parent / "glm-models.json").unlink()
    rep_stale = rc.run_review_clients(sel_g, pkt_g, catalog, policy, executables=exes, glm_profile=glm_prof)
    assert rep_stale.results[0].status == rc.STATUS_REFUSED
    assert "glm_profile_stale" in (rep_stale.results[0].error or "")

    # 3. Non-existent Anthropic claude_config_dir
    sel_c, pkt_c = rcf.make_selection_and_packet(repo, [claude_e], "high")
    rep_anth = rc.run_review_clients(
        sel_c, pkt_c, catalog, policy, executables=exes, claude_config_dir=tmp_path / "no-such-claude"
    )
    assert rep_anth.results[0].status == rc.STATUS_REFUSED
    assert "does not exist" in (rep_anth.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []


def test_host_dispatch_enforces_eligibility_and_active_model(tmp_path: Path) -> None:
    """Host branch must validate level eligibility and compare HostSessionConfig.active_model_id."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session
    called = [False]

    def _handler(_rec: object, _b: bytes) -> dict[str, object]:
        called[0] = True
        return {"status": "completed", "model": host_e.canonical_model_id, "structured_output": rcf.VALID_REVIEW_PAYLOAD}

    # 1. active_model_id mismatch -> refused, handler never called
    sel_keep, pkt_keep = rcf.make_selection_and_packet(
        repo, [host_e], None, mode="current_session", preserves_host=True
    )
    rep_m = rc.run_review_clients(
        sel_keep, pkt_keep, catalog, policy,
        host_session=rc.HostSessionConfig(active_model_id="wrong-host-model", handler=_handler),
    )
    assert rep_m.results[0].status == rc.STATUS_REFUSED
    assert "host_model_mismatch" in (rep_m.results[0].error or "")
    assert called[0] is False

    # 2. preserves_host=False with unsupported level -> refused by validate_level_eligibility
    sel_lvl, pkt_lvl = rcf.make_selection_and_packet(
        repo, [host_e], "xhigh", mode="current_session", preserves_host=False, fresh_session_required=False
    )
    rep_l = rc.run_review_clients(
        sel_lvl, pkt_lvl, catalog, policy,
        host_session=rc.HostSessionConfig(
            can_change_level=True, active_model_id=host_e.canonical_model_id, handler=_handler
        ),
    )
    assert rep_l.results[0].status == rc.STATUS_REFUSED
    assert "unsupported_level" in (rep_l.results[0].error or "")
    assert called[0] is False


def test_conflicting_provider_metadata_rejected_across_all_clients(tmp_path: Path) -> None:
    """Conflicting model/served_model or effort fields must reject as mismatch, never confirm."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)

    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    host_e = catalog.current_session
    assert codex_e and claude_e and agy_e

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e, agy_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        codex_spec={
            "stdout_text": json.dumps(
                {"type": "turn.completed", "model": "gpt-6.2-sol", "served_model": "gpt-6-luna", "reasoning_effort": "high"}
            ) + "\n",
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "claude-opus-5-5",
                    "served_model": "claude-sonnet-5-5",
                    "output_config": {"effort": "high"},
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
        agy_spec={
            "stdout_text": json.dumps(
                {
                    "status": "SUCCESS",
                    "model": "gemini-4-neon-high",
                    "served_model": "gemini-4-neon-low",
                    "effort": "high",
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    for res in report.results:
        assert res.status == rc.STATUS_MISMATCH
        assert res.model_confirmation == rc.CONFIRM_MISMATCH
        assert res.review_payload is None
        assert "conflicting_metadata" in (res.error or "")

    # Host conflicting model vs served_model
    sel_h, pkt_h = rcf.make_selection_and_packet(
        repo, [host_e], None, mode="current_session", preserves_host=True
    )
    rep_h = rc.run_review_clients(
        sel_h, pkt_h, catalog, policy,
        host_session=rc.HostSessionConfig(
            handler=lambda _r, _b: {
                "status": "completed",
                "model": host_e.canonical_model_id,
                "served_model": "different-model",
                "structured_output": rcf.VALID_REVIEW_PAYLOAD,
            }
        ),
    )
    assert rep_h.results[0].status == rc.STATUS_MISMATCH
    assert rep_h.results[0].model_confirmation == rc.CONFIRM_MISMATCH
    assert rep_h.results[0].review_payload is None


def test_to_model_review_result_preserves_confirmation_status() -> None:
    """to_model_review_result must retain observed settings and confirmation fields."""
    res_unknown = rc.ClientReviewResult(
        position=1, destination_provider="anthropic", client="claude",
        requested_model="claude-opus-5-5", requested_thinking_level="high",
        observed_model=None, observed_thinking_level=None,
        model_confirmation=rc.CONFIRM_UNKNOWN, thinking_level_confirmation=rc.CONFIRM_UNKNOWN,
        status=rc.STATUS_COMPLETED, process_started=True, temp_cleaned=True, bytes_sent=100,
    )
    converted = res_unknown.to_model_review_result("/tmp/f.json")
    assert converted.status == "completed"
    assert converted.observed_model is None
    assert converted.observed_thinking_level is None
    assert converted.model_confirmation == rc.CONFIRM_UNKNOWN
    assert converted.thinking_level_confirmation == rc.CONFIRM_UNKNOWN

    res_conf = replace(
        res_unknown,
        observed_model="claude-opus-5-5",
        observed_thinking_level="high",
        model_confirmation=rc.CONFIRM_CONFIRMED,
        thinking_level_confirmation=rc.CONFIRM_CONFIRMED,
    )
    c2 = res_conf.to_model_review_result()
    assert c2.observed_model == "claude-opus-5-5"
    assert c2.observed_thinking_level == "high"
    assert c2.model_confirmation == rc.CONFIRM_CONFIRMED
    assert c2.thinking_level_confirmation == rc.CONFIRM_CONFIRMED


def test_workspace_cleanup_does_not_chmod_symlink_targets(tmp_path: Path) -> None:
    """IsolatedClientWorkspace cleanup must never chmod symlink targets outside the workspace."""
    repo = rcf.make_sample_repo(tmp_path)
    outside = tmp_path / "outside-ro.txt"
    outside.write_text("keep read-only", encoding="utf-8")  # single-writer: test tmp_path
    os.chmod(outside, 0o400)
    try:
        ws = rce.IsolatedClientWorkspace(repo)
        ws.prepare(b"{}", rc.REVIEW_RESPONSE_SCHEMA)
        assert ws.out_dir is not None
        os.symlink(outside, ws.out_dir / "escape-link")
        assert ws.cleanup() is True
        assert stat.S_IMODE(outside.stat().st_mode) == 0o400
    finally:
        os.chmod(outside, 0o600)


def test_codex_malformed_event_type_and_bounded_last_message(tmp_path: Path) -> None:
    """Unhashable JSONL event.type must not crash, and oversized last_message must be rejected."""
    bad_jsonl = (
        json.dumps({"type": ["unhashable"], "item": {"type": {"nested": 1}}}) + "\n"
        + json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high"}) + "\n"
    )
    msg_file = tmp_path / "last.json"
    msg_file.write_text(json.dumps(rcf.VALID_REVIEW_PAYLOAD), encoding="utf-8")  # single-writer: test tmp_path

    outcome = rce.SubprocessOutcome(0, bad_jsonl.encode("utf-8"), b"", False, False, False, False, 0.1)
    parsed = rcco.parse_codex_output(outcome, msg_file, max_output_bytes=4096)
    assert parsed.error is None
    assert parsed.review_payload == rcf.VALID_REVIEW_PAYLOAD

    # Oversized last_message rejected with bounded read
    big_file = tmp_path / "big.json"
    big_file.write_bytes(b"a" * 2048)  # single-writer: test tmp_path
    parsed_big = rcco.parse_codex_output(outcome, big_file, max_output_bytes=256)
    assert parsed_big.is_malformed is True
    assert "exceeded size cap" in (parsed_big.error or "")


def test_timeout_kills_surviving_child_process_group(tmp_path: Path) -> None:
    """Timeout cleanup must SIGKILL surviving children even if leader exits immediately on SIGTERM."""
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "spawner.py"
    script.write_text(  # single-writer: test tmp_path
        textwrap.dedent(
            f"""\
            import signal, subprocess, sys, time
            from pathlib import Path

            child = subprocess.Popen(
                [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"]
            )
            Path({str(pid_file)!r}).write_text(str(child.pid), encoding="utf-8")
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            time.sleep(30)
            """
        ),
        encoding="utf-8",
    )
    outcome = rce.run_bounded_subprocess(
        (sys.executable, str(script)),
        cwd=str(tmp_path),
        env=dict(os.environ),
        stdin_bytes=b"",
        timeout_seconds=0.35,
    )
    assert outcome.timed_out is True
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    # Give OS a tiny moment to reap the SIGKILLed grandchild
    alive = True
    for _ in range(25):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False


def test_denied_outbound_scan_reports_temp_cleaned_true(tmp_path: Path, monkeypatch) -> None:
    """Denied outbound scan must report temp_cleaned=True after PrivateWorkspace exits."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [claude_e], "high")
    monkeypatch.setattr(rp, "scan_outbound_bytes", lambda *_a, **_kw: (False, "denied_content: test"))
    exes, recs = _make_stub_exes(tmp_path)
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    assert report.results[0].status == rc.STATUS_REFUSED
    assert report.results[0].temp_cleaned is True
    assert report.all_temps_cleaned is True
    assert rcf.read_records(recs["claude"]) == []


def test_world_writable_path_strictly_rejected_even_on_ci(
    tmp_path: Path, monkeypatch
) -> None:
    """Production PATH strictly rejects world-writable directories, even when GITHUB_ACTIONS=true."""
    repo = tmp_path / "repo"
    repo.mkdir()
    ww_dir = tmp_path / "ww_bin"
    ww_dir.mkdir(mode=0o755)
    os.chmod(ww_dir, 0o777)
    try:
        with monkeypatch.context() as mp:
            mp.setenv("GITHUB_ACTIONS", "true")
            mp.setenv("PATH", str(ww_dir))
            assert rpf.safe_executable_path(repo) == ""
    finally:
        os.chmod(ww_dir, 0o755)


def test_glm_non_file_sources_never_fallback_to_cached_mapping(tmp_path: Path) -> None:
    """process_env and unknown GLM profile sources must re-verify live state, never use cached maps."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, settings_path = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    glm_e = catalog.get_entry("zai", "glm-5.4")
    assert glm_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [glm_e], "high")
    exes, recs = _make_stub_exes(
        tmp_path,
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "glm-5.4",
                    "output_config": {"effort": "high"},
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )

    # 1. Unknown/cached source is refused even with populated token_to_wire
    unknown_prof = replace(glm_prof, source="manual_cache")
    rep_unk = rc.run_review_clients(
        sel, packet, catalog, policy, executables=exes, glm_profile=unknown_prof
    )
    assert rep_unk.results[0].status == rc.STATUS_REFUSED
    assert "glm_profile_unverified_source" in (rep_unk.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []

    # 2. process_env source with empty/stale live env is refused
    env_prof = replace(glm_prof, source="process_env")
    rep_stale = rc.run_review_clients(
        sel, packet, catalog, policy, executables=exes, glm_profile=env_prof, parent_env={}
    )
    assert rep_stale.results[0].status == rc.STATUS_REFUSED
    assert "glm_profile_stale" in (rep_stale.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []

    # 3. process_env source with different live CLAUDE_CONFIG_DIR is refused
    other_dir = tmp_path / "other-.claude-glm"
    other_dir.mkdir()
    rep_dir = rc.run_review_clients(
        sel,
        packet,
        catalog,
        policy,
        executables=exes,
        glm_profile=env_prof,
        parent_env={
            "CLAUDE_CONFIG_DIR": str(other_dir),
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.4",
        },
    )
    assert rep_dir.results[0].status == rc.STATUS_REFUSED
    assert "glm_profile_stale" in (rep_dir.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []

    # 4. process_env source with matching live env succeeds
    rep_ok = rc.run_review_clients(
        sel,
        packet,
        catalog,
        policy,
        executables=exes,
        glm_profile=env_prof,
        parent_env={
            "CLAUDE_CONFIG_DIR": str(settings_path.parent),
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.4",
        },
    )
    assert rep_ok.results[0].status == rc.STATUS_COMPLETED
    recs_ok = rcf.read_records(recs["claude"])
    assert len(recs_ok) == 1
    assert recs_ok[0]["env_anthropic_default_opus"] == "glm-5.4"


def test_catalog_alias_substitution_and_account_boundary_drift_refused(tmp_path: Path) -> None:
    """Catalog alias rewrites or account-boundary changes must never silently replace approved model."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    exes, recs = _make_stub_exes(tmp_path)

    # 1. Catalog moves 'gpt-6.2-sol' to an alias of a different canonical model
    replaced_entry = replace(
        codex_e,
        canonical_model_id="gpt-6.3-replacement",
        aliases=("gpt-6.2-sol",),
    )
    alias_cat = rm.ModelCatalog(
        schema_version=catalog.schema_version,
        current_session=catalog.current_session,
        providers={**catalog.providers, "openai": (replaced_entry,)},
        all_providers_recommendations=catalog.all_providers_recommendations,
        warnings=catalog.warnings,
        discovery_meta=catalog.discovery_meta,
    )
    assert alias_cat.get_entry("openai", "gpt-6.2-sol") == replaced_entry
    rep_alias = rc.run_review_clients(sel, packet, alias_cat, policy, executables=exes)
    assert rep_alias.results[0].status == rc.STATUS_REFUSED
    assert rep_alias.results[0].process_started is False
    assert "unlisted_model" in (rep_alias.results[0].error or "")
    assert rcf.read_records(recs["codex"]) == []

    # 2. Catalog changes account_boundary for the same canonical ID
    diff_acct_entry = replace(codex_e, account_boundary="openai:other-account")
    acct_cat = rm.ModelCatalog(
        schema_version=catalog.schema_version,
        current_session=catalog.current_session,
        providers={**catalog.providers, "openai": (diff_acct_entry,)},
        all_providers_recommendations=catalog.all_providers_recommendations,
        warnings=catalog.warnings,
        discovery_meta=catalog.discovery_meta,
    )
    rep_acct = rc.run_review_clients(sel, packet, acct_cat, policy, executables=exes)
    assert rep_acct.results[0].status == rc.STATUS_REFUSED
    assert rep_acct.results[0].process_started is False
    assert "account_boundary_mismatch" in (rep_acct.results[0].error or "")
    assert rcf.read_records(recs["codex"]) == []

    # 3. Direct validate_level_eligibility rejects both canonical ID and account_boundary mismatch
    rec = packet.recipients[0]
    assert "model_id_mismatch" in (rct.validate_level_eligibility(replaced_entry, "high", rec) or "")
    assert "account_boundary_mismatch" in (
        rct.validate_level_eligibility(diff_acct_entry, "high", rec) or ""
    )


def test_workspace_cleanup_does_not_chmod_hardlink_targets(tmp_path: Path) -> None:
    """IsolatedClientWorkspace cleanup must never chmod hard-linked external files."""
    repo = rcf.make_sample_repo(tmp_path)
    outside = tmp_path / "outside-hardlink-ro.txt"
    outside.write_text("keep read-only", encoding="utf-8")  # single-writer: test tmp_path
    os.chmod(outside, 0o400)
    try:
        ws = rce.IsolatedClientWorkspace(repo)
        ws.prepare(b"{}", rc.REVIEW_RESPONSE_SCHEMA)
        assert ws.out_dir is not None
        os.link(outside, ws.out_dir / "escape-hardlink")
        nested = ws.out_dir / "nested_ro"
        nested.mkdir(mode=0o700)
        (nested / "inner.txt").write_text("inner", encoding="utf-8")  # single-writer: test tmp_path
        os.chmod(nested / "inner.txt", 0o400)
        os.chmod(nested, 0o500)
        assert ws.cleanup() is True
        assert stat.S_IMODE(outside.stat().st_mode) == 0o400
    finally:
        os.chmod(outside, 0o600)


def test_leader_exit_with_surviving_pipe_holder_enforces_timeout(tmp_path: Path) -> None:
    """A descendant holding stdout after the leader exits 0 must still hit timeout and be killed."""
    pid_file = tmp_path / "pipe_holder.pid"
    script = tmp_path / "leader_exits_early.py"
    script.write_text(  # single-writer: test tmp_path
        textwrap.dedent(
            f"""\
            import subprocess, sys
            from pathlib import Path

            child = subprocess.Popen(
                [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"]
            )
            Path({str(pid_file)!r}).write_text(str(child.pid), encoding="utf-8")
            print("leader done", flush=True)
            raise SystemExit(0)
            """
        ),
        encoding="utf-8",
    )
    outcome = rce.run_bounded_subprocess(
        (sys.executable, str(script)),
        cwd=str(tmp_path),
        env=dict(os.environ),
        stdin_bytes=b"",
        timeout_seconds=0.35,
    )
    assert outcome.timed_out is True
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    alive = True
    for _ in range(25):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False


def test_validate_review_payload_rejects_null_finding_paths(tmp_path: Path) -> None:
    """Schema requires an array when finding.paths is present; explicit null must be rejected."""
    finding_null = dict(rcf.VALID_REVIEW_PAYLOAD["findings"][0])
    finding_null["paths"] = None
    bad_payload = {
        "summary": "Review summary",
        "dimensions_covered": ["testing"],
        "findings": [finding_null],
    }
    valid, err = rct.validate_review_payload(bad_payload)
    assert valid is None
    assert err is not None and "paths must be a non-empty list of strings" in err

    # Omitted or empty paths must also be rejected so findings survive synthesis
    finding_omitted = {k: v for k, v in rcf.VALID_REVIEW_PAYLOAD["findings"][0].items() if k != "paths"}
    omitted_payload = {
        "summary": "Review summary",
        "dimensions_covered": ["testing"],
        "findings": [finding_omitted],
    }
    valid_om, err_om = rct.validate_review_payload(omitted_payload)
    assert valid_om is None and err_om is not None and "paths" in err_om

    finding_empty = dict(rcf.VALID_REVIEW_PAYLOAD["findings"][0], paths=[])
    valid_em, err_em = rct.validate_review_payload({
        "summary": "Review summary",
        "dimensions_covered": ["testing"],
        "findings": [finding_empty],
    })
    assert valid_em is None and err_em is not None and "paths" in err_em

    # End-to-end client run rejects explicit null paths as STATUS_MALFORMED
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes, _ = _make_stub_exes(
        tmp_path,
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "claude-opus-5-5",
                    "output_config": {"effort": "high"},
                    "structured_output": bad_payload,
                }
            )
        },
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes)
    assert report.results[0].status == rc.STATUS_MALFORMED
    assert report.results[0].review_payload is None
    assert "paths must be a non-empty list of strings" in (report.results[0].error or "")
