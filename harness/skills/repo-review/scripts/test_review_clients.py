"""Tests for review_clients.py and per-client adapters (Codex, Claude/GLM, Agy, Host)."""
from __future__ import annotations

import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_clients as rc  # noqa: E402
import review_packet as rp  # noqa: E402


def _all_stubs(
    tmp_path: Path,
    *,
    codex_spec: dict[str, object] | None = None,
    claude_spec: dict[str, object] | None = None,
    agy_spec: dict[str, object] | None = None,
) -> tuple[rc.ClientExecutables, dict[str, Path]]:
    stub_dir = tmp_path / "stubs"
    default_review = json.dumps(rcf.VALID_REVIEW_PAYLOAD)
    c_exe, c_rec = rcf.make_recording_stub(
        stub_dir,
        "codex-stub",
        codex_spec
        or {
            "stdout_text": json.dumps(
                {"type": "turn.completed", "model": "gpt-6.2-sol", "reasoning_effort": "high", "cost_usd": 0.04}
            )
            + "\n",
            "write_last_message": default_review,
        },
    )
    cl_exe, cl_rec = rcf.make_recording_stub(
        stub_dir,
        "claude-stub",
        claude_spec
        or {
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "claude-opus-5-5",
                    "output_config": {"effort": "high"},
                    "total_cost_usd": 0.07,
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    ag_exe, ag_rec = rcf.make_recording_stub(
        stub_dir,
        "agy-stub",
        agy_spec
        or {
            "stdout_text": json.dumps(
                {
                    "status": "SUCCESS",
                    "model": "gemini-4-neon-high",
                    "effort": "high",
                    "cost_usd": 0.02,
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    exes = rc.ClientExecutables(
        codex=str(c_exe), claude=str(cl_exe), agy=str(ag_exe), allow_explicit_paths=True
    )
    return exes, {"codex": c_rec, "claude": cl_rec, "agy": ag_rec}


def test_codex_claude_agy_success_and_isolation(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)

    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    assert codex_e and claude_e and agy_e

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e, agy_e], "high")
    exes, recs = _all_stubs(tmp_path)
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)

    assert report.all_temps_cleaned is True
    assert len(report.results) == 3
    for res in report.results:
        assert res.status == rc.STATUS_COMPLETED
        assert res.model_confirmation == rc.CONFIRM_CONFIRMED
        assert res.thinking_level_confirmation == rc.CONFIRM_CONFIRMED
        assert res.requested_thinking_level == "high"
        assert res.observed_thinking_level == "high"
        assert res.review_payload == rcf.VALID_REVIEW_PAYLOAD
        assert res.temp_cleaned is True

    # Verify recorded args, read-only cwd outside target, and zero target writes
    codex_call = rcf.read_records(recs["codex"])[0]
    assert "exec" in codex_call["argv"]
    assert "model_reasoning_effort=high" in codex_call["argv"]
    assert "-s" in codex_call["argv"] and "read-only" in codex_call["argv"]
    assert "--ephemeral" in codex_call["argv"]
    assert "--ignore-user-config" in codex_call["argv"]
    assert codex_call["cwd_writable"] is False
    assert codex_call["packet_exists"] is True
    assert not str(codex_call["cwd"]).startswith(str(repo))

    claude_call = rcf.read_records(recs["claude"])[0]
    assert "--effort" in claude_call["argv"] and "high" in claude_call["argv"]
    at_idx = claude_call["argv"].index("--allowedTools")
    assert claude_call["argv"][at_idx + 1] == f"Read(//{str(claude_call['cwd']).lstrip('/')}/**)"
    assert "--tools" in claude_call["argv"] and "Read" in claude_call["argv"]
    assert "--no-session-persistence" in claude_call["argv"]
    assert "--strict-mcp-config" in claude_call["argv"]
    assert claude_call["env_effort"] == "high"
    assert claude_call["env_claude_config_dir"] is None
    assert claude_call["cwd_writable"] is False

    agy_call = rcf.read_records(recs["agy"])[0]
    assert "--model" in agy_call["argv"] and "gemini-4-neon-high" in agy_call["argv"]
    assert "--effort" in agy_call["argv"] and "high" in agy_call["argv"]
    assert "--mode" in agy_call["argv"] and "plan" in agy_call["argv"]
    assert "--sandbox" in agy_call["argv"]
    assert "--no-server" in agy_call["argv"]
    assert agy_call["cwd_writable"] is False

    # Zero writes to target repository
    assert rp.verify_packet_integrity(packet).ok is True


def test_glm_effort_env_override_and_zero_settings_mutation(tmp_path: Path) -> None:
    """[HARDENED:G-02] CLAUDE_CODE_EFFORT_LEVEL overrides settings.json without mutating it."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, settings_path = rcf.make_glm_profile(tmp_path)
    before_sha = rcf.file_sha256(settings_path)
    before_mtime = settings_path.stat().st_mtime_ns

    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    glm_e = catalog.get_entry("zai", "glm-5.4")
    assert glm_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [glm_e], "high")
    exes, recs = _all_stubs(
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
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    res = report.results[0]
    assert res.status == rc.STATUS_COMPLETED
    assert res.model_confirmation == rc.CONFIRM_CONFIRMED
    assert res.thinking_level_confirmation == rc.CONFIRM_CONFIRMED

    call = rcf.read_records(recs["claude"])[0]
    # Profile settings.json has CLAUDE_CODE_EFFORT_LEVEL=max, child env MUST override to high
    assert call["env_effort"] == "high"
    assert call["env_claude_config_dir"] == str(settings_path.parent.resolve())
    assert "--model" in call["argv"] and "opus" in call["argv"]
    at_idx = call["argv"].index("--allowedTools")
    assert call["argv"][at_idx + 1] == f"Read(//{str(call['cwd']).lstrip('/')}/**)"
    assert "--bare" not in call["argv"]
    # Zero mutation of permanent profile settings.json
    assert rcf.file_sha256(settings_path) == before_sha
    assert settings_path.stat().st_mtime_ns == before_mtime
    # Unselected clients never started
    assert rcf.read_records(recs["codex"]) == []
    assert rcf.read_records(recs["agy"]) == []


def test_glm_unconfigured_refused_without_anthropic_fallback(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    glm_e = catalog.get_entry("zai", "glm-5.4")
    assert glm_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [glm_e], "high")
    exes, recs = _all_stubs(tmp_path)
    absent = rcd.GlmProfile(False, None, {}, None, "absent")
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=absent)
    assert report.results[0].status == rc.STATUS_REFUSED
    assert report.results[0].process_started is False
    assert "glm_profile_unconfigured" in (report.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []


def test_unsupported_level_and_fixed_level_no_translation(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof, include_fixed_model=True)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)

    agy_e = catalog.get_entry("google", "gemini-4-neon")
    fixed_e = catalog.get_entry("openai", "gpt-6.1-fixed")
    assert agy_e and fixed_e

    # Request xhigh on gemini-4-neon (only supports low/medium/high) and fixed-high model -> both refused
    sel, packet = rcf.make_selection_and_packet(repo, [agy_e, fixed_e], "xhigh")
    exes, recs = _all_stubs(tmp_path)
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    assert [r.status for r in report.results] == [rc.STATUS_REFUSED, rc.STATUS_REFUSED]
    assert all(not r.process_started for r in report.results)
    assert "unsupported_level" in (report.results[0].error or "")
    assert "fixed_level_mismatch" in (report.results[1].error or "")
    assert rcf.read_records(recs["agy"]) == []
    assert rcf.read_records(recs["codex"]) == []

    # Fixed model succeeds ONLY when shared choice matches its verified level ("high")
    sel_ok, pkt_ok = rcf.make_selection_and_packet(repo, [fixed_e], "high")
    exes_ok, _ = _all_stubs(
        tmp_path / "ok",
        codex_spec={
            "stdout_text": json.dumps({"type": "turn.completed", "model": "gpt-6.1-fixed", "reasoning_effort": "high"}) + "\n",
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
    )
    rep_ok = rc.run_review_clients(sel_ok, pkt_ok, catalog, policy, executables=exes_ok, glm_profile=glm_prof)
    assert rep_ok.results[0].status == rc.STATUS_COMPLETED


def test_wrong_served_model_and_wrong_effort_rejected_as_mismatch(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)

    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert codex_e and claude_e
    sel, packet = rcf.make_selection_and_packet(repo, [codex_e, claude_e], "high")
    exes, _ = _all_stubs(
        tmp_path,
        codex_spec={
            "stdout_text": json.dumps({"type": "turn.completed", "model": "gpt-6-luna", "reasoning_effort": "high"}) + "\n",
            "write_last_message": json.dumps(rcf.VALID_REVIEW_PAYLOAD),
        },
        claude_spec={
            "stdout_text": json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "model": "claude-opus-5-5",
                    "output_config": {"effort": "low"},
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    r_codex, r_claude = report.results
    assert r_codex.status == rc.STATUS_MISMATCH
    assert r_codex.model_confirmation == rc.CONFIRM_MISMATCH
    assert r_codex.requested_model == "gpt-6.2-sol"
    assert r_codex.observed_model == "gpt-6-luna"
    assert r_codex.review_payload is None

    assert r_claude.status == rc.STATUS_MISMATCH
    assert r_claude.thinking_level_confirmation == rc.CONFIRM_MISMATCH
    assert r_claude.requested_thinking_level == "high"
    assert r_claude.observed_thinking_level == "low"
    assert r_claude.review_payload is None


def test_missing_provider_confirmation_stays_unknown(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert claude_e is not None
    sel, packet = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes, _ = _all_stubs(
        tmp_path,
        claude_spec={"stdout_text": json.dumps({"type": "result", "subtype": "success", "is_error": False, "structured_output": rcf.VALID_REVIEW_PAYLOAD})},
    )
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    res = report.results[0]
    assert res.status == rc.STATUS_COMPLETED
    assert res.observed_model is None
    assert res.observed_thinking_level is None
    assert res.model_confirmation == rc.CONFIRM_UNKNOWN
    assert res.thinking_level_confirmation == rc.CONFIRM_UNKNOWN


def test_denied_packet_and_unselected_process_never_start(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    (repo / "README.md").write_text("# Sample Repo\nclient-confidential notice\n", encoding="utf-8")
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    # Sensitive repo without openai opt-in -> openai denied, 0 processes started
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=False)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    assert codex_e and claude_e

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    exes, recs = _all_stubs(tmp_path)
    report = rc.run_review_clients(sel, packet, catalog, policy, executables=exes, glm_profile=glm_prof)
    assert report.results[0].status == rc.STATUS_REFUSED
    assert report.results[0].process_started is False
    assert rcf.read_records(recs["codex"]) == []
    assert rcf.read_records(recs["claude"]) == []

    # Clean repo, then mutate file after packet creation -> changed_evidence blocks dispatch
    clean_repo = rcf.make_sample_repo(tmp_path / "clean")
    policy_ok = rcf.make_trusted_policy(tmp_path / "policy2", clean_repo, allow_openai=True)
    sel2, packet2 = rcf.make_selection_and_packet(clean_repo, [claude_e], "high")
    (clean_repo / "app" / "main.py").write_text("# modified after packet\n", encoding="utf-8")
    report2 = rc.run_review_clients(sel2, packet2, catalog, policy_ok, executables=exes, glm_profile=glm_prof)
    assert report2.results[0].status == rc.STATUS_REFUSED
    assert "changed_evidence" in (report2.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []

    # Unconfirmed selection -> refused, 0 processes started
    sel3, packet3 = rcf.make_selection_and_packet(clean_repo, [claude_e], "high", confirmed=False)
    report3 = rc.run_review_clients(sel3, packet3, catalog, policy_ok, executables=exes, glm_profile=glm_prof)
    assert report3.results[0].status == rc.STATUS_REFUSED
    assert "unconfirmed_selection" in (report3.results[0].error or "")
    assert rcf.read_records(recs["claude"]) == []


def test_malformed_timeout_quota_and_cancellation(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    agy_e = catalog.get_entry("google", "gemini-4-neon")
    assert codex_e and claude_e and agy_e

    # 1. Malformed response (invalid schema)
    sel_m, pkt_m = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes_m, _ = _all_stubs(
        tmp_path / "mal",
        claude_spec={"stdout_text": json.dumps({"type": "result", "subtype": "success", "is_error": False, "structured_output": {"summary": "only summary"}})},
    )
    rep_m = rc.run_review_clients(sel_m, pkt_m, catalog, policy, executables=exes_m)
    assert rep_m.results[0].status == rc.STATUS_MALFORMED
    assert rep_m.all_temps_cleaned is True

    # 2. Oversized output capped -> malformed
    exes_cap, _ = _all_stubs(tmp_path / "cap", claude_spec={"stdout_repeat_bytes": 4096})
    rep_cap = rc.run_review_clients(sel_m, pkt_m, catalog, policy, executables=exes_cap, max_output_bytes=512)
    assert rep_cap.results[0].status == rc.STATUS_MALFORMED

    # 3. Quota refusal
    sel_q, pkt_q = rcf.make_selection_and_packet(repo, [agy_e], "high")
    exes_q, _ = _all_stubs(
        tmp_path / "quota",
        agy_spec={"exit_code": 1, "stderr_text": "HTTP 429 insufficient_quota: credit balance exhausted"},
    )
    rep_q = rc.run_review_clients(sel_q, pkt_q, catalog, policy, executables=exes_q)
    assert rep_q.results[0].status == rc.STATUS_QUOTA_REFUSED

    # 3b. The next reviewer does not start after a quota refusal
    sel_q2, pkt_q2 = rcf.make_selection_and_packet(repo, [agy_e, claude_e], "high")
    exes_q2, recs_q2 = _all_stubs(
        tmp_path / "quota2",
        agy_spec={"exit_code": 1, "stderr_text": "HTTP 429 insufficient_quota: credit balance exhausted"},
    )
    rep_q2 = rc.run_review_clients(sel_q2, pkt_q2, catalog, policy, executables=exes_q2)
    assert [r.status for r in rep_q2.results] == [rc.STATUS_QUOTA_REFUSED, rc.STATUS_REFUSED]
    assert "stopped_limit" in (rep_q2.results[1].error or "")
    assert rcf.read_records(recs_q2["claude"]) == []

    # 4. Timeout
    sel_t, pkt_t = rcf.make_selection_and_packet(repo, [codex_e], "high")
    exes_t, _ = _all_stubs(tmp_path / "tmo", codex_spec={"sleep_seconds": 5.0})
    rep_t = rc.run_review_clients(sel_t, pkt_t, catalog, policy, executables=exes_t, timeout_seconds=0.25)
    assert rep_t.results[0].status == rc.STATUS_TIMEOUT
    assert rep_t.all_temps_cleaned is True

    # 5. Mid-flight cancellation
    cancel_ev = threading.Event()
    timer = threading.Timer(0.15, cancel_ev.set)
    timer.start()
    try:
        rep_c = rc.run_review_clients(
            sel_t, pkt_t, catalog, policy, executables=exes_t, timeout_seconds=5.0, cancel_event=cancel_ev
        )
    finally:
        timer.cancel()
    assert rep_c.results[0].status == rc.STATUS_CANCELLED
    assert rep_c.all_temps_cleaned is True


def test_host_session_preserves_or_requires_fresh_session(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    host_e = catalog.current_session

    # Changed thinking level on active session that cannot change settings -> refused
    sel_chg, pkt_chg = rcf.make_selection_and_packet(
        repo, [host_e], "high", mode="current_session", preserves_host=False, fresh_session_required=True
    )
    rep_chg = rc.run_review_clients(sel_chg, pkt_chg, catalog, policy, host_session=rc.HostSessionConfig())
    assert rep_chg.results[0].status == rc.STATUS_REFUSED
    assert "fresh_session_required" in (rep_chg.results[0].error or "")

    # Preserving host settings succeeds with host handler
    sel_keep, pkt_keep = rcf.make_selection_and_packet(
        repo, [host_e], None, mode="current_session", preserves_host=True
    )
    host_cfg = rc.HostSessionConfig(
        handler=lambda _rec, _b: {
            "status": "completed",
            "model": host_e.canonical_model_id,
            "structured_output": rcf.VALID_REVIEW_PAYLOAD,
        }
    )
    rep_keep = rc.run_review_clients(sel_keep, pkt_keep, catalog, policy, host_session=host_cfg)
    assert rep_keep.results[0].status == rc.STATUS_COMPLETED
    assert rep_keep.results[0].model_confirmation == rc.CONFIRM_CONFIRMED
    assert rep_keep.results[0].thinking_level_confirmation == rc.CONFIRM_UNKNOWN


def test_tampered_packet_recipient_refused_zero_spawn(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert codex_e is not None

    sel, packet = rcf.make_selection_and_packet(repo, [codex_e], "high")
    bad_rec = replace(packet.recipients[0], canonical_model_id="gpt-6.2-astra")
    tampered_packet = replace(packet, recipients=(bad_rec,))
    exes, recs = _all_stubs(tmp_path)
    report = rc.run_review_clients(sel, tampered_packet, catalog, policy, executables=exes)
    assert report.results[0].status == rc.STATUS_REFUSED
    assert "unselected_recipient" in (report.results[0].error or "")
    assert rcf.read_records(recs["codex"]) == []


def test_agy_sibling_variant_mismatch_and_boundary_guards(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo)

    agy_e = catalog.get_entry("google", "gemini-4-neon")
    claude_e = catalog.get_entry("anthropic", "claude-opus-5-5")
    codex_e = catalog.get_entry("openai", "gpt-6.2-sol")
    assert agy_e and claude_e and codex_e

    # 1. Agy serves sibling variant -low when -high was requested -> rejected as mismatch
    sel_a, pkt_a = rcf.make_selection_and_packet(repo, [agy_e], "high")
    exes_a, _ = _all_stubs(
        tmp_path / "agy_mis",
        agy_spec={
            "stdout_text": json.dumps(
                {
                    "status": "SUCCESS",
                    "model": "gemini-4-neon-low",
                    "effort": "low",
                    "structured_output": rcf.VALID_REVIEW_PAYLOAD,
                }
            )
        },
    )
    rep_a = rc.run_review_clients(sel_a, pkt_a, catalog, policy, executables=exes_a)
    assert rep_a.results[0].status == rc.STATUS_MISMATCH
    assert rep_a.results[0].model_confirmation == rc.CONFIRM_MISMATCH
    assert rep_a.results[0].review_payload is None

    # 2. Anthropic rejects .claude-glm profile directory (strict profile separation)
    sel_cl, pkt_cl = rcf.make_selection_and_packet(repo, [claude_e], "high")
    exes_cl, recs_cl = _all_stubs(tmp_path / "sep")
    rep_sep = rc.run_review_clients(
        sel_cl, pkt_cl, catalog, policy, executables=exes_cl,
        glm_profile=glm_prof, claude_config_dir=glm_prof.config_dir,
    )
    assert rep_sep.results[0].status == rc.STATUS_REFUSED
    assert "anthropic_boundary_violation" in (rep_sep.results[0].error or "")
    assert rcf.read_records(recs_cl["claude"]) == []

    # 2b. So does a profile whose settings send Claude Code through a gateway
    gateway = tmp_path / "gateway-profile"
    gateway.mkdir()
    (gateway / "settings.json").write_text('{"env": {"CLAUDE_CODE_USE_GATEWAY": "1"}}', encoding="utf-8")
    rep_gw = rc.run_review_clients(sel_cl, pkt_cl, catalog, policy, executables=exes_cl, claude_config_dir=gateway)
    assert rep_gw.results[0].status == rc.STATUS_REFUSED
    assert "send text to another company" in (rep_gw.results[0].error or "")
    assert rcf.read_records(recs_cl["claude"]) == []

    # 3. Executable inside target_root is rejected without spawning
    evil_exe, evil_rec = rcf.make_recording_stub(repo / "bin", "evil-codex", {})
    sel_e, pkt_e = rcf.make_selection_and_packet(repo, [codex_e], "high")
    exes_e = rc.ClientExecutables(codex=str(evil_exe), allow_explicit_paths=True)
    rep_e = rc.run_review_clients(sel_e, pkt_e, catalog, policy, executables=exes_e)
    assert rep_e.results[0].status == rc.STATUS_REFUSED
    assert "executable_inside_target_rejected" in (rep_e.results[0].error or "")
    assert rcf.read_records(evil_rec) == []

    # 4. Pre-cancelled event starts zero processes
    ev = threading.Event()
    ev.set()
    rep_pre = rc.run_review_clients(sel_cl, pkt_cl, catalog, policy, executables=exes_cl, cancel_event=ev)
    assert rep_pre.results[0].status == rc.STATUS_CANCELLED
    assert rep_pre.results[0].process_started is False
    assert rcf.read_records(recs_cl["claude"]) == []
