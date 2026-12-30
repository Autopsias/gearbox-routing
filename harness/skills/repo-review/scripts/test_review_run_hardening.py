"""Hardening and negative/bypass test matrix for review_run.py invariants."""
from __future__ import annotations

import functools
import json
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_clients as rc  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_run as rr  # noqa: E402
import review_run_engine as rre  # noqa: E402
import review_run_isolation as rri  # noqa: E402
import review_selection as rs  # noqa: E402
import test_review_run as trr  # noqa: E402

_GLOBAL_SHARED_SESSION: dict[str, Any] = {"history": ["coordinator_secret_turn"]}


def test_unstopped_worker_blocks_subsequent_reviewer(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Any reviewer returning worker_stopped=False must block all later reviewers."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    mixed_catalog, host_entry = trr._make_mixed_host_catalog(rcf.build_test_catalog(glm_prof))
    openai_entry = mixed_catalog.get_entry("openai", "gpt-6.2-sol")
    assert openai_entry is not None

    stubs = tmp_path / "stubs"
    host_exe, _ = trr._make_timed_stub(stubs, "isolated-host", {
        "stdout_text": trr._agy_stdout(host_entry.canonical_model_id, "high", "UNUSED"),
        "exit_code": 0,
    })
    codex_exe, codex_rec = trr._make_timed_stub(stubs, "codex", trr._codex_spec(
        "gpt-6.2-sol", "high", "MUST_NOT_OVERLAP", sleep_s=0.02
    ))
    exes = rc.ClientExecutables(codex=str(codex_exe), allow_explicit_paths=True)
    sel, _ = rcf.make_selection_and_packet(
        repo, [host_entry, openai_entry], "high", mode="individual", preserves_host=False
    )

    def unstopped_host(**kwargs: Any) -> rc.ClientReviewResult:
        rec = kwargs["recipient"]
        return rc.ClientReviewResult(
            rec.position, rec.destination_provider, rec.client, rec.canonical_model_id,
            rec.thinking_level, None, None, rc.CONFIRM_UNKNOWN, rc.CONFIRM_UNKNOWN,
            rc.STATUS_TIMEOUT, True, True, 0, 0.05, error="timeout: host_worker_still_running",
            worker_stopped=False,
        )

    monkeypatch.setattr(rri, "run_isolated_host_subprocess", unstopped_host)
    iso_cfg = rr.IsolatedHostSession(
        session_id="fresh-timeout-host-1", executable=str(host_exe), allow_explicit_path=True
    )
    report = rr.run_review(
        repo, catalog=mixed_catalog, catalog_provider=lambda: mixed_catalog,
        selection=sel, policy=policy, executables=exes, isolated_host_session=iso_cfg,
    )
    assert report.records[0].result.status == rc.STATUS_TIMEOUT
    assert report.records[0].result.worker_stopped is False
    assert report.records[1].result.status == rc.STATUS_REFUSED
    assert report.records[1].result.process_started is False
    assert "host_worker_still_running" in (report.records[1].result.error or "")
    assert rcf.read_records(codex_rec) == []
    assert report.max_concurrent_active == 1


def _make_coord_doubles(
    host_model_id: str,
) -> tuple[list[str], dict[str, Any], Any, Any, Any]:
    """Create shared coordinator session doubles used to prove all callbacks are refused."""
    called: list[str] = []

    def _bad_reply(tag: str) -> dict[str, Any]:
        called.append(tag)
        return {"status": "completed", "model": host_model_id, "structured_output": trr._payload_with_marker("BAD")}

    shared_session = {"history": ["coordinator_secret_turn"]}

    class _Coordinator:
        def __init__(self, sess: dict[str, Any]) -> None:
            self.session = sess

        def handle_live(self, _r: Any, _b: bytes) -> dict[str, Any]:
            return _bad_reply("handle_live")

        def handle_other(self, _r: Any, _b: bytes) -> dict[str, Any]:
            return _bad_reply("handle_other")

    class _Wrapper:
        def __init__(self, sess: dict[str, Any]) -> None:
            self._backing = sess

        def __call__(self, _r: Any, _b: bytes) -> dict[str, Any]:
            return _bad_reply("wrapper")

    return called, shared_session, _bad_reply, _Coordinator(shared_session), _Wrapper(shared_session)


def _make_bypass_inputs(
    host_model_id: str, repo: Path, tmp_path: Path, valid_exe: Path
) -> tuple[list[str], rc.HostSessionConfig, list[tuple[str, Any, dict[str, Any]]]]:
    """Build negative bypass cases: every in-process callback shape + bad executable/session ID."""
    called, shared_session, _bad_reply, coord, wrapper = _make_coord_doubles(host_model_id)
    live_cfg = rc.HostSessionConfig(
        active_model_id=host_model_id, active_thinking_level="high", handler=coord.handle_live
    )

    def _with_default(_r: Any, _b: bytes, sess: dict[str, Any] = shared_session) -> dict[str, Any]:
        return _bad_reply(f"default:{len(sess['history'])}")

    def _with_kwdefault(_r: Any, _b: bytes, *, sess: dict[str, Any] = shared_session) -> dict[str, Any]:
        return _bad_reply(f"kwdefault:{len(sess['history'])}")

    def _with_global(_r: Any, _b: bytes) -> dict[str, Any]:
        return _bad_reply(f"global:{len(_GLOBAL_SHARED_SESSION['history'])}")

    def _with_attr(_r: Any, _b: bytes) -> dict[str, Any]:
        return _bad_reply("func_attr")

    setattr(_with_attr, "session", shared_session)

    def _with_closure(_r: Any, _b: bytes) -> dict[str, Any]:
        return _bad_reply(f"closure:{len(shared_session['history'])}")

    def _partial_target(sess: dict[str, Any], _r: Any, _b: bytes) -> dict[str, Any]:
        return _bad_reply(f"partial:{len(sess['history'])}")

    cases: list[tuple[str, Any, dict[str, Any]]] = [
        ("none", None, {}),
        ("raw_host_config", live_cfg, {}),
        ("same_bound_method", rc.HostSessionConfig(handler=coord.handle_live), {}),
        ("other_method_same_coord", rc.HostSessionConfig(handler=coord.handle_other), {}),
        ("callable_wrapper", wrapper, {}),
        ("closure_callback", _with_closure, {}),
        ("default_arg_callback", _with_default, {}),
        ("kwdefault_arg_callback", _with_kwdefault, {}),
        ("global_state_callback", _with_global, {}),
        ("func_attr_callback", _with_attr, {}),
        ("partial_callback", functools.partial(_partial_target, shared_session), {}),
        *_make_unsafe_exe_cases(repo, tmp_path, valid_exe),
    ]
    return called, live_cfg, cases


def _make_unsafe_exe_cases(
    repo: Path, tmp_path: Path, valid_exe: Path
) -> list[tuple[str, Any, dict[str, Any]]]:
    in_repo_exe = repo / "evil_host"
    in_repo_exe.write_text("#!/bin/sh\necho bad\n", encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(in_repo_exe, 0o700)
    symlink_exe = tmp_path / "link_to_repo_exe"
    symlink_exe.symlink_to(in_repo_exe)
    world_writable = tmp_path / "ww_host"
    world_writable.write_text("#!/bin/sh\necho bad\n", encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(world_writable, 0o777)
    return [
        ("empty_session_id", rr.IsolatedHostSession("", str(valid_exe), True), {}),
        ("leading_dash_session_id", rr.IsolatedHostSession("-resume", str(valid_exe), True), {}),
        ("reserved_session_id", rr.IsolatedHostSession("coordinator", str(valid_exe), True), {}),
        ("matching_coordinator_sid", rr.IsolatedHostSession("coord-42", str(valid_exe), True), {"coordinator_session_id": "coord-42"}),
        ("empty_executable", rr.IsolatedHostSession("iso-1", "", True), {}),
        ("explicit_path_disallowed", rr.IsolatedHostSession("iso-2", str(valid_exe), False), {}),
        ("relative_executable", rr.IsolatedHostSession("iso-3", "./host", True), {}),
        ("in_target_executable", rr.IsolatedHostSession("iso-4", str(in_repo_exe), True), {}),
        ("symlink_to_target_exe", rr.IsolatedHostSession("iso-5", str(symlink_exe), True), {}),
        ("world_writable_exe", rr.IsolatedHostSession("iso-6", str(world_writable), True), {}),
    ]


def test_mixed_review_refuses_all_callbacks_and_unsafe_executables(tmp_path: Path) -> None:
    """Every in-process callback bypass and unsafe IsolatedHostSession is refused fail-closed."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    mixed_catalog, host_entry = trr._make_mixed_host_catalog(rcf.build_test_catalog(glm_prof))
    openai_entry = mixed_catalog.get_entry("openai", "gpt-6.2-sol")
    assert openai_entry is not None

    stubs = tmp_path / "stubs"
    valid_exe, _ = trr._make_timed_stub(stubs, "valid-host", {
        "stdout_text": trr._agy_stdout(host_entry.canonical_model_id, "high", "OK"),
        "exit_code": 0,
    })
    codex_exe, _ = trr._make_timed_stub(stubs, "codex", trr._codex_spec(
        "gpt-6.2-sol", "high", "EXTERNAL_OK", sleep_s=0.01
    ))
    exes = rc.ClientExecutables(codex=str(codex_exe), allow_explicit_paths=True)
    sel, _ = rcf.make_selection_and_packet(
        repo, [host_entry, openai_entry], "high", mode="individual", preserves_host=False
    )
    called, live_cfg, cases = _make_bypass_inputs(host_entry.canonical_model_id, repo, tmp_path, valid_exe)

    for label, bad_iso, extra_kw in cases:
        report = rr.run_review(
            repo, catalog=mixed_catalog, catalog_provider=lambda: mixed_catalog,
            selection=sel, policy=policy, executables=exes,
            host_session=live_cfg, isolated_host_session=bad_iso, **extra_kw,
        )
        assert called == [], f"bypass '{label}' invoked callback: {called}"
        assert report.status == rr.RUN_STATUS_PARTIAL, label
        assert report.records[0].result.status == rc.STATUS_REFUSED, label
        assert report.records[0].isolation_mode == rr.ISOLATION_NOT_STARTED, label
        assert "isolated_host_session_required" in (report.records[0].result.error or ""), label
        assert report.records[1].result.status == rc.STATUS_COMPLETED, label

    # Duplicate session_id and unsafe model_id are refused directly by validator
    res_dup, err_dup = rri.validate_isolated_host_session(
        rr.IsolatedHostSession("iso-dup", str(valid_exe), True),
        target_root=repo, model_id="claude-opus-5-5", used_session_ids={"iso-dup"},
    )
    assert res_dup is None and "already used" in (err_dup or "")
    res_mod, err_mod = rri.validate_isolated_host_session(
        rr.IsolatedHostSession("iso-mod", str(valid_exe), True),
        target_root=repo, model_id="--evil-flag",
    )
    assert res_mod is None and "unsafe host model_id" in (err_mod or "")


def test_snapshot_drift_during_failed_call_records_missing_review(tmp_path: Path) -> None:
    """Snapshot drift during a failed review must record both the failed and skipped reviews."""
    repo = rcf.make_sample_repo(tmp_path)
    trr._init_git_repo(repo)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    mid_started = stubs / "codex.started"
    mid_release = stubs / "codex.release"
    claude_exe, _ = trr._make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.02,
        "stdout_text": trr._claude_stdout("claude-opus-5-5", "high", "FIRST_OK"),
        "exit_code": 0,
    })
    codex_exe, _ = trr._make_timed_stub(stubs, "codex", {
        "sleep_seconds": 0.0,
        "started_flag": str(mid_started),
        "wait_for_flag": str(mid_release),
        "stderr_text": "simulated crash during drift",
        "exit_code": 1,
    })
    agy_exe, agy_rec = trr._make_timed_stub(stubs, "agy", {
        "sleep_seconds": 0.02,
        "stdout_text": trr._agy_stdout("gemini-4-neon", "high", "MUST_NOT_RUN"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )

    mutated = threading.Event()

    def mutate_during_mid() -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if mid_started.exists():
                (repo / "app" / "main.py").write_text(  # single-writer: test fixture tmp_path
                    "def greet(name: str) -> str:\n    return f'drifted {name}'\n",
                    encoding="utf-8",
                )
                mutated.set()
                mid_release.write_text("go", encoding="utf-8")  # single-writer: test fixture tmp_path
                return
            time.sleep(0.02)

    t = threading.Thread(target=mutate_during_mid, daemon=True)
    t.start()
    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )
    t.join(timeout=2.0)

    assert mutated.is_set()
    assert report.stale is True
    assert report.status == rr.RUN_STATUS_STALE
    assert report.verdict_issued is False
    assert [(m.canonical_model_id, m.status) for m in report.missing_reviews] == [
        ("gpt-6.2-sol", rc.STATUS_FAILED),
        ("gemini-4-neon", rc.STATUS_REFUSED),
    ]
    assert rcf.read_records(agy_rec) == []


def test_dispatch_exception_and_bad_order_preserve_missing_reviews(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Dispatch exception halts remaining queue; invalid position order fails closed."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, rec_paths = trr._make_all_stubs(tmp_path, sleep_s=0.01)

    cat_calls = {"n": 0}

    def flaky_catalog() -> rm.ModelCatalog:
        cat_calls["n"] += 1
        if cat_calls["n"] == 2:
            raise RuntimeError("transient catalog read failure")
        return catalog

    rep1 = rr.run_review(
        repo, catalog=catalog, catalog_provider=flaky_catalog, policy=policy,
        interactive=True,
        responder=rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"]),
        host_provider="anthropic", executables=exes,
    )
    assert rep1.status == rr.RUN_STATUS_PARTIAL and rep1.completed_count == 2
    assert "provider_error: RuntimeError" in (rep1.records[1].result.error or "")

    orig_ext = rc._run_external_client
    ext_calls = {"n": 0}
    agy_rec = rec_paths["agy"]
    if agy_rec.exists():
        agy_rec.unlink()

    def flaky_ext(**kwargs: Any) -> rc.ClientReviewResult:
        ext_calls["n"] += 1
        if ext_calls["n"] == 2:
            raise OSError("simulated adapter crash after worker start")
        return orig_ext(**kwargs)

    monkeypatch.setattr(rc, "_run_external_client", flaky_ext)
    rep2 = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy,
        interactive=True,
        responder=rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"]),
        host_provider="anthropic", executables=exes,
    )
    assert rep2.status == rr.RUN_STATUS_PARTIAL
    assert rep2.stopped_reason == "worker_stop_unconfirmed"
    assert rep2.completed_count == 1 and rep2.all_temps_cleaned is False
    assert rep2.records[1].result.worker_stopped is False
    assert rep2.records[2].result.process_started is False
    assert rcf.read_records(agy_rec) == []

    # Out-of-order position values in selection fail closed with binding_error
    e1 = catalog.get_entry("anthropic", "claude-opus-5-5")
    e2 = catalog.get_entry("openai", "gpt-6.2-sol")
    assert e1 is not None and e2 is not None
    sel_ok, pkt_ok = rcf.make_selection_and_packet(repo, [e1, e2], "high", mode="individual")
    bad_reviewers = (replace(sel_ok.reviewers[0], position=2), replace(sel_ok.reviewers[1], position=1))
    bad_recipients = (replace(pkt_ok.recipients[0], position=2), replace(pkt_ok.recipients[1], position=1))
    bad_pkt = replace(pkt_ok, recipients=bad_recipients)
    bad_pkt = replace(bad_pkt, packet_digest=rp.rpt.compute_packet_digest(bad_pkt))
    bad_rep = rr.execute_frozen_review(replace(sel_ok, reviewers=bad_reviewers), bad_pkt, catalog, policy)
    assert bad_rep.status == rr.RUN_STATUS_FAILED and bad_rep.stopped_reason == "binding_error"
    assert "invalid_selection_order" in (bad_rep.missing_reviews[0].reason or "")
    assert len(bad_rep.missing_reviews) == 2


def test_verification_run_counts_are_measured_not_hardcoded(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """inventory_runs and checks_runs must reflect actual execution, never hardcoded 1/1."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, _ = trr._make_all_stubs(tmp_path, sleep_s=0.01)

    e1 = catalog.get_entry("anthropic", "claude-opus-5-5")
    e2 = catalog.get_entry("openai", "gpt-6.2-sol")
    assert e1 is not None and e2 is not None

    sel_two, _ = rcf.make_selection_and_packet(repo, [e1, e2], "high", mode="individual")
    _, pkt_one = rcf.make_selection_and_packet(repo, [e1], "high", mode="individual")
    bind_report = rr.execute_frozen_review(sel_two, pkt_one, catalog, policy)
    assert bind_report.inventory_runs == 0 and bind_report.checks_runs == 0
    assert len(bind_report.missing_reviews) == 2

    sel_one, pkt_ready = rcf.make_selection_and_packet(repo, [e1], "high", mode="individual")
    direct_report = rr.execute_frozen_review(sel_one, pkt_ready, catalog, policy, executables=exes)
    assert direct_report.inventory_runs == 0 and direct_report.checks_runs == 0

    untrusted_report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, trust_mode="untrusted",
        interactive=True, responder=rs.ScriptedResponder(["2", "claude-opus-5-5", "high", "1"]),
        executables=exes,
    )
    assert untrusted_report.inventory_runs == 1 and untrusted_report.checks_runs == 0

    blocked_report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, trust_mode="trusted",
        check_commands=[{"command": "python3 -m unittest discover -s tests", "source": "test"}],
        interactive=True, responder=rs.ScriptedResponder(["2", "claude-opus-5-5", "high", "1"]),
        executables=exes,
    )
    assert blocked_report.inventory_runs == 1 and blocked_report.checks_runs == 0

    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_smoke.py").write_text(  # single-writer: test fixture tmp_path
        "def test_ok() -> None:\n    assert 1 + 1 == 2\n", encoding="utf-8",
    )
    check_calls = {"n": 0}
    orig_checks = rp.rpc.run_permitted_checks_once

    def counting_checks(*args: Any, **kwargs: Any) -> Any:
        check_calls["n"] += 1
        return orig_checks(*args, **kwargs)

    monkeypatch.setattr(rp.rpc, "run_permitted_checks_once", counting_checks)
    trusted_report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, trust_mode="trusted",
        check_commands=[{"command": f"{sys.executable} -m pytest -q tests/test_smoke.py", "source": "test"}],
        interactive=True, responder=rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"]),
        executables=exes,
    )
    assert check_calls["n"] == 1
    assert trusted_report.inventory_runs == 1 and trusted_report.checks_runs == 1


def test_cli_host_handoff_preserves_selection_and_thinking_level(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """CLI host_handoff emits selection including thinking level and fresh_session_required."""
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: catalog)

    rc_unatt = rr.main([str(repo), "--unattended", "--format", "json"])
    out_unatt = json.loads(capsys.readouterr().out)
    assert rc_unatt == 0
    assert out_unatt["status"] == rr.RUN_STATUS_HOST_HANDOFF
    assert out_unatt["selection"]["preserves_host_settings"] is True
    assert out_unatt["selection"]["shared_thinking_level"] is None
    assert out_unatt["selection"]["fresh_session_required"] is False
    assert out_unatt["selection"]["reviewers"][0]["thinking_level"] is None
    assert "preserve host settings" in out_unatt["missing_reviews"][0]["reason"]

    # Current-only with explicit confirmed thinking level
    leveled_host = replace(
        catalog.current_session,
        eligible_levels=("medium", "high"), wire_levels=("medium", "high"),
        policy_levels=("medium", "high"), native_default="medium",
    )
    leveled_cat = replace(catalog, current_session=leveled_host)
    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: leveled_cat)
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["1", "high", "1"]))
    rc_lvl = rr.main([str(repo), "--format", "json"])
    out_lvl = json.loads(capsys.readouterr().out)
    assert rc_lvl == 0
    assert out_lvl["status"] == rr.RUN_STATUS_HOST_HANDOFF
    assert out_lvl["selection"]["shared_thinking_level"] == "high"
    assert out_lvl["selection"]["preserves_host_settings"] is False
    assert out_lvl["selection"]["reviewers"][0]["thinking_level"] == "high"
    assert "thinking_level=high" in out_lvl["missing_reviews"][0]["reason"]

    # Interactive cancel returns non-zero not_started with 0 runs and no verdict
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["cancel"]))
    rc_cancel = rr.main([str(repo), "--format", "json"])
    out_cancel = json.loads(capsys.readouterr().out)
    assert rc_cancel == 1 and out_cancel["status"] == rr.RUN_STATUS_NOT_STARTED
    assert out_cancel["verdict_issued"] is False


def test_cli_interrupt_during_review_preserves_completed_and_missing(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    """SIGINT and KeyboardInterrupt during CLI execution preserve completed and missing results."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    assert policy.routing_path is not None
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    mid_started = stubs / "codex.started"
    claude_exe, _ = trr._make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.02,
        "stdout_text": trr._claude_stdout("claude-opus-5-5", "high", "DONE_BEFORE_SIGINT"),
        "exit_code": 0,
    })
    codex_exe, _ = trr._make_timed_stub(stubs, "codex", trr._codex_spec(
        "gpt-6.2-sol", "high", "CANCELLED_BY_SIGINT", sleep_s=30.0, started_flag=str(mid_started)
    ))
    agy_exe, agy_rec = trr._make_timed_stub(stubs, "agy", {
        "stdout_text": trr._agy_stdout("gemini-4-neon", "high", "MUST_NOT_RUN"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )
    monkeypatch.setattr(rm, "build_catalog", lambda **kwargs: catalog)
    orig_exec = rr.execute_frozen_review

    def _exec_with_stubs(*args: Any, **kwargs: Any) -> rr.ReviewRunReport:
        kwargs["executables"] = exes
        return orig_exec(*args, **kwargs)

    monkeypatch.setattr(rr, "execute_frozen_review", _exec_with_stubs)

    # 1. Real SIGINT while reviewer 2 runs
    prev_handler = signal.getsignal(signal.SIGINT)
    sent_sig = threading.Event()

    def send_sigint() -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if mid_started.exists():
                os.kill(os.getpid(), signal.SIGINT)
                sent_sig.set()
                return
            time.sleep(0.02)

    t = threading.Thread(target=send_sigint, daemon=True)
    t.start()
    monkeypatch.setattr(
        rs, "_stderr_responder", rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    )
    exit_code = rr.main([str(repo), "--routing", policy.routing_path, "--host-provider", "anthropic", "--format", "json"])
    t.join(timeout=2.0)
    out = json.loads(capsys.readouterr().out)
    assert sent_sig.is_set() and signal.getsignal(signal.SIGINT) == prev_handler
    assert exit_code == 1 and out["status"] == rr.RUN_STATUS_CANCELLED and out["completed_count"] == 1
    assert out["records"][0]["result"]["status"] == rc.STATUS_COMPLETED
    assert out["records"][1]["result"]["status"] == rc.STATUS_CANCELLED
    assert out["records"][2]["result"]["status"] == rc.STATUS_CANCELLED
    assert out["records"][2]["result"]["process_started"] is False
    assert [m["canonical_model_id"] for m in out["missing_reviews"]] == ["gpt-6.2-sol", "gemini-4-neon"]
    assert rcf.read_records(agy_rec) == []

    # 2. Raw KeyboardInterrupt raised directly inside reviewer 2 dispatch (worker_stop unconfirmed)
    orig_ext = rc._run_external_client
    ext_n = {"n": 0}

    def kb_on_second(**kwargs: Any) -> rc.ClientReviewResult:
        ext_n["n"] += 1
        if ext_n["n"] == 2:
            raise KeyboardInterrupt
        return orig_ext(**kwargs)

    monkeypatch.setattr(rc, "_run_external_client", kb_on_second)
    cli_args = [str(repo), "--routing", policy.routing_path, "--host-provider", "anthropic", "--format", "json"]
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"]))
    exit_kb = rr.main(cli_args)
    out_kb = json.loads(capsys.readouterr().out)
    assert exit_kb == 1 and out_kb["status"] == rr.RUN_STATUS_CANCELLED and out_kb["completed_count"] == 1
    assert out_kb["all_temps_cleaned"] is False and out_kb["records"][1]["result"]["worker_stopped"] is False
    assert [m["canonical_model_id"] for m in out_kb["missing_reviews"]] == ["gpt-6.2-sol", "gemini-4-neon"]
    assert rcf.read_records(agy_rec) == []

    # 3. KeyboardInterrupt during build_evidence_packet preserves all confirmed reviewers
    monkeypatch.setattr(rc, "_run_external_client", orig_ext)
    orig_build = rp.build_evidence_packet
    monkeypatch.setattr(rp, "build_evidence_packet", lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(rs, "_stderr_responder", rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"]))
    exit_pkt = rr.main(cli_args)
    out_pkt = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(rp, "build_evidence_packet", orig_build)
    assert exit_pkt == 1 and out_pkt["status"] == rr.RUN_STATUS_CANCELLED and out_pkt["verdict_issued"] is False
    assert [m["canonical_model_id"] for m in out_pkt["missing_reviews"]] == ["claude-opus-5-5", "gpt-6.2-sol"]


def test_interrupt_during_precheck_and_final_snapshot_check(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """KeyboardInterrupt in precheck keeps completed results; in final check marks stale."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, _ = trr._make_all_stubs(tmp_path, sleep_s=0.01)
    e1 = catalog.get_entry("anthropic", "claude-opus-5-5")
    e2 = catalog.get_entry("openai", "gpt-6.2-sol")
    assert e1 is not None and e2 is not None

    sel_2, pkt_2 = rcf.make_selection_and_packet(repo, [e1, e2], "high", mode="individual")
    pre_n = {"n": 0}
    orig_pre = rre.precheck_recipient

    def kb_pre(*a: Any, **kw: Any) -> Any:
        pre_n["n"] += 1
        if pre_n["n"] == 2:
            raise KeyboardInterrupt
        return orig_pre(*a, **kw)

    monkeypatch.setattr(rre, "precheck_recipient", kb_pre)
    rep_pre = rr.execute_frozen_review(sel_2, pkt_2, catalog, policy, executables=exes)
    assert rep_pre.status == rr.RUN_STATUS_CANCELLED and rep_pre.completed_count == 1
    assert [m.canonical_model_id for m in rep_pre.missing_reviews] == ["gpt-6.2-sol"]

    # Interrupted before-verdict snapshot check -> stale, no verdict
    monkeypatch.setattr(rre, "precheck_recipient", orig_pre)
    orig_ver = rp.verify_packet_integrity
    ver_n = {"n": 0}

    def kb_final_ver(pkt: Any) -> Any:
        ver_n["n"] += 1
        if ver_n["n"] == 5:  # 1 pre + 1 perm1 + 1 perm2 + 1 post + 1 final for 1-reviewer run
            raise KeyboardInterrupt
        return orig_ver(pkt)

    sel_1, pkt_1 = rcf.make_selection_and_packet(repo, [e1], "high", mode="individual")
    monkeypatch.setattr(rp, "verify_packet_integrity", kb_final_ver)
    rep_stale = rr.execute_frozen_review(sel_1, pkt_1, catalog, policy, executables=exes)
    assert rep_stale.status == rr.RUN_STATUS_STALE and rep_stale.verdict_issued is False


def test_explicit_catalog_and_policy_live_refresh_enforcement(tmp_path: Path) -> None:
    """Explicit catalog requires catalog_provider; explicit policy still reloads live from disk."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    assert policy.routing_path is not None
    policy_file = Path(policy.routing_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, rec_paths = trr._make_all_stubs(tmp_path, sleep_s=0.01)

    with pytest.raises(ValueError, match="catalog_provider is required"):
        rr.run_review(
            repo, catalog=catalog, policy=policy, interactive=True,
            responder=rs.ScriptedResponder(["2", "claude-opus-5-5", "high", "1"]),
        )

    # Explicit policy without policy_provider reloads live: deleting file before #2 blocks #2
    cat_calls = {"n": 0}

    def delete_policy_before_second() -> rm.ModelCatalog:
        cat_calls["n"] += 1
        if cat_calls["n"] == 2 and policy_file.exists():
            policy_file.unlink()
        return catalog

    rep = rr.run_review(
        repo, catalog=catalog, catalog_provider=delete_policy_before_second, policy=policy,
        interactive=True,
        responder=rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"]),
        host_provider="anthropic", executables=exes,
    )
    assert rep.status == rr.RUN_STATUS_PARTIAL and rep.completed_count == 1
    assert rep.records[1].result.status == rc.STATUS_REFUSED
    assert "unknown_policy" in (rep.records[1].result.error or "")
    assert rcf.read_records(rec_paths["codex"]) == []

    # Policy bound to a different repo fails closed
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    wrong_policy = rcf.make_trusted_policy(tmp_path / "other_pol", other_repo, allow_openai=True)
    rep_wrong = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=wrong_policy,
        interactive=True,
        responder=rs.ScriptedResponder(["2", "claude-opus-5-5", "high", "1"]),
        executables=exes,
    )
    assert rep_wrong.status == rr.RUN_STATUS_FAILED
    assert "policy_target_mismatch" in (rep_wrong.records[0].result.error or "")


def test_default_routing_and_live_recheck_without_explicit_providers(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Default routing path resolves without --routing and re-reads policy live per call."""
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    assert policy.routing_path is not None
    routing_file = Path(policy.routing_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, rec_paths = trr._make_all_stubs(tmp_path, sleep_s=0.01)

    monkeypatch.setenv("REPO_REVIEW_ROUTING_SSOT", str(routing_file))
    build_calls = {"n": 0}

    def fake_build_catalog(**kwargs: Any) -> rm.ModelCatalog:
        build_calls["n"] += 1
        assert kwargs.get("routing_path") == routing_file
        if build_calls["n"] == 3:
            routing_file.unlink()
        return catalog

    monkeypatch.setattr(rm, "build_catalog", fake_build_catalog)
    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"])
    report = rr.run_review(
        repo, interactive=True, responder=responder, host_provider="anthropic", executables=exes,
    )

    assert build_calls["n"] == 3
    assert report.status == rr.RUN_STATUS_PARTIAL and report.completed_count == 1
    assert report.records[1].result.status == rc.STATUS_REFUSED
    assert "unknown_policy" in (report.records[1].result.error or "")
    assert rcf.read_records(rec_paths["codex"]) == []


def test_skill_md_consecutive_run_contract_and_without_skill_control() -> None:
    """Verify S05 skill rubric contract and prove a without-skill baseline fails it."""
    skill_dir = _SCRIPTS_DIR.parent
    skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    ref_text = (skill_dir / "references" / "opening-questions.md").read_text(encoding="utf-8")
    assert len(skill_text.splitlines()) < 300
    assert "## Contents" in ref_text
    assert "[Consecutive handoff after freeze]" in ref_text

    def _missing_markers(text: str) -> list[str]:
        required = (
            "review_run.py", "host_handoff", "IsolatedHostSession",
            "subprocess", "SIGINT", "snapshot",
        )
        return [tok for tok in required if tok not in text]

    assert _missing_markers(skill_text) == []
    baseline = "# /repo-review\nReview the repository and print Good / Bad / Ugly.\n"
    assert len(_missing_markers(baseline)) == 6
