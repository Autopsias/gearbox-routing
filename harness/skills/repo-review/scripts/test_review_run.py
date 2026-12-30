"""Tests for review_run.py — consecutive isolated multi-model execution for /repo-review."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _review_clients_fixture as rcf  # noqa: E402
import review_clients as rc  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_run as rr  # noqa: E402
import review_selection as rs  # noqa: E402

_TIMED_STUB_BODY = textwrap.dedent(
    """\
    import json, os, sys, time
    from pathlib import Path

    record_path = Path({record_path!r})
    spec = json.loads(Path({spec_path!r}).read_text(encoding="utf-8"))
    stdin_bytes = sys.stdin.buffer.read()
    started = time.monotonic()

    if spec.get("started_flag"):
        Path(spec["started_flag"]).write_text("started", encoding="utf-8")

    wait_flag = spec.get("wait_for_flag")
    if wait_flag:
        wait_deadline = time.monotonic() + float(spec.get("wait_timeout_seconds", 30.0))
        while time.monotonic() < wait_deadline and not Path(wait_flag).exists():
            time.sleep(0.02)

    sleep_s = float(spec.get("sleep_seconds", 0.0))
    if sleep_s > 0:
        time.sleep(sleep_s)

    if spec.get("write_last_message"):
        for idx, arg in enumerate(sys.argv):
            if arg == "-o" and idx + 1 < len(sys.argv):
                Path(sys.argv[idx + 1]).write_text(spec["write_last_message"], encoding="utf-8")

    finished = time.monotonic()
    pkt_text = stdin_bytes.decode("utf-8", errors="replace")
    entry = {{
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "argv": sys.argv,
        "started": started,
        "finished": finished,
        "stdin_len": len(stdin_bytes),
        "stdin_text": pkt_text,
        "env_keys": sorted(os.environ.keys()),
        "env_values_joined": " ".join(os.environ.values()),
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


def _make_timed_stub(stub_dir: Path, name: str, spec: dict[str, Any]) -> tuple[Path, Path]:
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub_root = stub_dir.resolve()
    record_path = (stub_root / f"{name}.records.json").resolve()
    spec_path = (stub_root / f"{name}.spec.json").resolve()
    exe_path = (stub_root / name).resolve()
    assert spec_path.is_relative_to(stub_root) and exe_path.is_relative_to(stub_root)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")  # single-writer: test fixture tmp_path
    code = f"#!{sys.executable}\n" + _TIMED_STUB_BODY.format(
        record_path=str(record_path), spec_path=str(spec_path)
    )
    exe_path.write_text(code, encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(exe_path, 0o700)
    return exe_path, record_path


def _payload_with_marker(marker: str) -> dict[str, Any]:
    return {
        "summary": f"Review summary {marker}",
        "dimensions_covered": ["architecture", "testing", "security"],
        "findings": [
            {
                "id": f"F-{marker}",
                "severity": "medium",
                "dimension": "testing",
                "title": f"Finding {marker}",
                "evidence": f"Evidence {marker} in app/main.py",
                "recommendation": "Add validation.",
                "paths": ["app/main.py"],
            }
        ],
    }


def _claude_stdout(model: str, level: str, marker: str) -> str:
    return json.dumps({
        "type": "result",
        "subtype": "success",
        "model": model,
        "effort": level,
        "total_cost_usd": 0.02,
        "structured_output": _payload_with_marker(marker),
    })


def _codex_spec(
    model: str, level: str, marker: str, *, sleep_s: float = 0.05,
    started_flag: str = "", wait_for_flag: str = "",
) -> dict[str, Any]:
    events = "\n".join([
        json.dumps({"type": "session.started", "model": model, "reasoning_effort": level}),
        json.dumps({"type": "turn.completed", "model": model, "reasoning_effort": level}),
    ]) + "\n"
    spec: dict[str, Any] = {
        "sleep_seconds": sleep_s,
        "stdout_text": events,
        "write_last_message": json.dumps(_payload_with_marker(marker)),
        "exit_code": 0,
    }
    if started_flag:
        spec["started_flag"] = started_flag
    if wait_for_flag:
        spec["wait_for_flag"] = wait_for_flag
    return spec


def _agy_stdout(model: str, level: str, marker: str) -> str:
    return json.dumps({
        "status": "completed",
        "model": model,
        "thinking_level": level,
        "structured_output": _payload_with_marker(marker),
    })


def _init_git_repo(repo: Path) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    for args in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        ["git", "commit", "-q", "-m", "initial"],
    ):
        res = subprocess.run(args, cwd=str(repo), env=env, capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), env=env, capture_output=True, text=True, check=False)
    assert head.returncode == 0
    return head.stdout.strip()


def _make_all_stubs(tmp_path: Path, *, sleep_s: float = 0.06) -> tuple[rc.ClientExecutables, dict[str, Path]]:
    stubs = tmp_path / "stubs"
    # Claude stub serves both anthropic and zai (claude-glm) by inspecting --model / env
    claude_exe, claude_rec = _make_timed_stub(stubs, "claude", {
        "sleep_seconds": sleep_s,
        "stdout_text": _claude_stdout("claude-opus-5-5", "high", "MARKER_CLAUDE_PASS"),
        "exit_code": 0,
    })
    codex_exe, codex_rec = _make_timed_stub(stubs, "codex", _codex_spec(
        "gpt-6.2-sol", "high", "MARKER_CODEX_PASS", sleep_s=sleep_s
    ))
    agy_exe, agy_rec = _make_timed_stub(stubs, "agy", {
        "sleep_seconds": sleep_s,
        "stdout_text": _agy_stdout("gemini-4-neon", "high", "MARKER_AGY_PASS"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )
    return exes, {"claude": claude_rec, "codex": codex_rec, "agy": agy_rec}


def test_all_providers_sequential_timestamps_digests_and_isolation(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    # Dynamic claude stub that echoes requested --model so both anthropic & zai confirm
    stubs = tmp_path / "stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    claude_rec = (stubs / "claude.records.json").resolve()
    claude_exe = (stubs / "claude").resolve()
    claude_code = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, sys, time
        from pathlib import Path
        rec_p = Path({str(claude_rec)!r})
        stdin_bytes = sys.stdin.buffer.read()
        started = time.monotonic()
        time.sleep(0.06)
        model = "claude-opus-5-5"
        for i, a in enumerate(sys.argv):
            if a == "--model" and i + 1 < len(sys.argv):
                model = sys.argv[i + 1]
        if os.environ.get("ANTHROPIC_DEFAULT_OPUS_MODEL"):
            model = os.environ["ANTHROPIC_DEFAULT_OPUS_MODEL"]
        marker = f"MARKER_REPLY_{{model}}"
        finished = time.monotonic()
        ex = json.loads(rec_p.read_text(encoding="utf-8")) if rec_p.exists() else []
        ex.append({{"started": started, "finished": finished, "model": model, "stdin_text": stdin_bytes.decode("utf-8", "replace")}})
        rec_p.write_text(json.dumps(ex), encoding="utf-8")
        out = {{
            "type": "result", "subtype": "success", "model": model, "effort": "high",
            "structured_output": {{
                "summary": f"Summary {{marker}}", "dimensions_covered": ["architecture"],
                "findings": [{{"id": "F-1", "severity": "low", "dimension": "architecture",
                              "title": marker, "evidence": "app/main.py", "recommendation": "ok", "paths": ["app/main.py"]}}],
            }},
        }}
        sys.stdout.write(json.dumps(out))
        """
    )
    claude_exe.write_text(claude_code, encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(claude_exe, 0o700)
    codex_exe, codex_rec = _make_timed_stub(stubs, "codex", _codex_spec(
        "gpt-6.2-astra", "high", "MARKER_REPLY_CODEX", sleep_s=0.06
    ))
    agy_exe, agy_rec = _make_timed_stub(stubs, "agy", {
        "sleep_seconds": 0.06,
        "stdout_text": _agy_stdout("gemini-4-neon", "high", "MARKER_REPLY_AGY"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )

    responder = rs.ScriptedResponder(["3", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes, glm_profile=glm_prof,
    )

    assert report.status == rr.RUN_STATUS_COMPLETED
    assert report.verdict_issued is True
    assert report.execution_mode == "multi_model"
    assert report.coordinator_role == "coordinator_only"
    assert report.inventory_runs == 1 and report.checks_runs == 0
    assert len(report.dimensions_preserved) == 7
    assert report.max_concurrent_active == 1
    assert report.confirmed_order == report.recorded_order
    assert len(report.records) == 4
    assert report.missing_reviews == ()
    assert report.all_temps_cleaned is True

    # Strict sequential timestamps and identical packet/snapshot digests
    for prev, nxt in zip(report.records, report.records[1:]):
        assert prev.finished_monotonic is not None and nxt.started_monotonic is not None
        assert nxt.started_monotonic >= prev.finished_monotonic
        assert nxt.packet_digest == prev.packet_digest == report.packet_digest
        assert nxt.snapshot_digest == prev.snapshot_digest == report.snapshot_digest

    # Verify zero prior-reply leakage in any reviewer's stdin payload
    all_inputs = (
        rcf.read_records(claude_rec) + rcf.read_records(codex_rec) + rcf.read_records(agy_rec)
    )
    assert len(all_inputs) == 4
    for rec_item in all_inputs:
        for secret in ("MARKER_REPLY_claude-opus-5-5", "MARKER_REPLY_CODEX", "MARKER_REPLY_AGY", "MARKER_REPLY_glm-5.4"):
            assert secret not in rec_item["stdin_text"]


def test_custom_list_two_models_from_one_provider(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    codex_rec = (stubs / "codex.records.json").resolve()
    codex_exe = (stubs / "codex").resolve()
    codex_code = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys, time
        from pathlib import Path
        rec_p = Path({str(codex_rec)!r})
        stdin_bytes = sys.stdin.buffer.read()
        time.sleep(0.05)
        model = ""
        out_file = None
        for i, a in enumerate(sys.argv):
            if a == "-m" and i + 1 < len(sys.argv):
                model = sys.argv[i + 1]
            if a == "-o" and i + 1 < len(sys.argv):
                out_file = Path(sys.argv[i + 1])
        ex = json.loads(rec_p.read_text(encoding="utf-8")) if rec_p.exists() else []
        ex.append({{"model": model, "stdin_text": stdin_bytes.decode("utf-8", "replace")}})
        rec_p.write_text(json.dumps(ex), encoding="utf-8")
        marker = f"OPENAI_MODEL_{{model}}"
        if out_file is not None:
            out_file.write_text(json.dumps({{
                "summary": marker, "dimensions_covered": ["testing"], "findings": [],
            }}), encoding="utf-8")
        sys.stdout.write(json.dumps({{"type": "turn.completed", "model": model, "reasoning_effort": "high"}}) + "\\n")
        """
    )
    codex_exe.write_text(codex_code, encoding="utf-8")  # single-writer: test fixture tmp_path
    os.chmod(codex_exe, 0o700)
    exes = rc.ClientExecutables(codex=str(codex_exe), allow_explicit_paths=True)

    responder = rs.ScriptedResponder(["2", "gpt-6.2-astra, gpt-6.2-sol", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )

    assert report.status == rr.RUN_STATUS_COMPLETED
    assert report.confirmed_order == (
        (1, "openai", "gpt-6.2-astra"),
        (2, "openai", "gpt-6.2-sol"),
    )
    assert report.recorded_order == report.confirmed_order
    assert report.max_concurrent_active == 1
    recs = rcf.read_records(codex_rec)
    assert [r["model"] for r in recs] == ["gpt-6.2-astra", "gpt-6.2-sol"]
    assert "OPENAI_MODEL_gpt-6.2-astra" not in recs[1]["stdin_text"]


def test_failed_middle_call_preserves_partial_and_continues(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    claude_exe, _ = _make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.04,
        "stdout_text": _claude_stdout("claude-opus-5-5", "high", "FIRST_OK"),
        "exit_code": 0,
    })
    codex_exe, codex_rec = _make_timed_stub(stubs, "codex", {
        "sleep_seconds": 0.04,
        "stderr_text": "simulated backend failure",
        "exit_code": 1,
    })
    agy_exe, _ = _make_timed_stub(stubs, "agy", {
        "sleep_seconds": 0.04,
        "stdout_text": _agy_stdout("gemini-4-neon", "high", "THIRD_OK"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )

    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )

    assert report.status == rr.RUN_STATUS_PARTIAL
    assert report.verdict_issued is True
    assert report.completed_count == 2
    assert [r.result.status for r in report.records] == [
        rc.STATUS_COMPLETED, rc.STATUS_FAILED, rc.STATUS_COMPLETED
    ]
    assert len(rcf.read_records(codex_rec)) == 1  # no silent retry
    assert len(report.missing_reviews) == 1
    assert report.missing_reviews[0].canonical_model_id == "gpt-6.2-sol"
    assert report.records[0].result.review_payload is not None
    assert "FIRST_OK" in report.records[0].result.review_payload["summary"]


def test_disappearing_model_refused_without_replacement_and_continues(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    full_catalog = rcf.build_test_catalog(glm_prof)
    exes, rec_paths = _make_all_stubs(tmp_path, sleep_s=0.04)

    # Remove openai/gpt-6.2-sol after selection completes
    calls = {"n": 0}

    def dynamic_catalog() -> rm.ModelCatalog:
        calls["n"] += 1
        if calls["n"] >= 2:
            pruned = dict(full_catalog.providers)
            pruned["openai"] = tuple(
                e for e in pruned["openai"] if e.canonical_model_id != "gpt-6.2-sol"
            )
            return rm.ModelCatalog(
                full_catalog.schema_version, full_catalog.current_session, pruned,
                full_catalog.all_providers_recommendations, full_catalog.warnings,
                full_catalog.discovery_meta,
            )
        return full_catalog

    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    report = rr.run_review(
        repo, catalog=full_catalog, catalog_provider=dynamic_catalog, policy=policy,
        interactive=True, responder=responder, host_provider="anthropic", executables=exes,
    )

    assert report.status == rr.RUN_STATUS_PARTIAL
    assert report.completed_count == 2
    assert report.records[1].result.status == rc.STATUS_REFUSED
    assert report.records[1].result.process_started is False
    assert report.records[1].result.bytes_sent == 0
    assert "unlisted_model" in (report.records[1].result.error or "")
    assert rcf.read_records(rec_paths["codex"]) == []  # never started or substituted
    assert [m.canonical_model_id for m in report.missing_reviews] == ["gpt-6.2-sol"]


def test_cancel_stops_queue_keeps_completed_and_no_call_after_cancel(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    started_flag = stubs / "codex.started"
    claude_exe, _ = _make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.04,
        "stdout_text": _claude_stdout("claude-opus-5-5", "high", "COMPLETED_BEFORE_CANCEL"),
        "exit_code": 0,
    })
    codex_exe, _ = _make_timed_stub(stubs, "codex", _codex_spec(
        "gpt-6.2-sol", "high", "CANCELLED_MIDWAY", sleep_s=30.0, started_flag=str(started_flag)
    ))
    agy_exe, agy_rec = _make_timed_stub(stubs, "agy", {
        "sleep_seconds": 0.04,
        "stdout_text": _agy_stdout("gemini-4-neon", "high", "MUST_NOT_RUN"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )

    cancel_ev = threading.Event()

    def trigger_cancel() -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if started_flag.exists():
                cancel_ev.set()
                return
            time.sleep(0.02)

    t = threading.Thread(target=trigger_cancel, daemon=True)
    t.start()
    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes, cancel_event=cancel_ev,
    )
    t.join(timeout=2.0)

    assert report.status == rr.RUN_STATUS_CANCELLED
    assert report.stopped_reason == "cancelled"
    assert report.completed_count == 1
    assert report.records[0].result.status == rc.STATUS_COMPLETED
    assert report.records[1].result.status == rc.STATUS_CANCELLED
    assert report.records[2].result.status == rc.STATUS_CANCELLED
    assert report.records[2].result.process_started is False
    assert rcf.read_records(agy_rec) == []  # zero calls after cancel
    assert [m.canonical_model_id for m in report.missing_reviews] == ["gpt-6.2-sol", "gemini-4-neon"]


def test_quota_exhausted_stops_queue_immediately(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    claude_exe, _ = _make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.03,
        "stdout_text": _claude_stdout("claude-opus-5-5", "high", "FIRST_OK"),
        "exit_code": 0,
    })
    codex_exe, _ = _make_timed_stub(stubs, "codex", {
        "sleep_seconds": 0.03,
        "stderr_text": "HTTP 429 rate limit exceeded: quota exhausted",
        "exit_code": 1,
    })
    agy_exe, agy_rec = _make_timed_stub(stubs, "agy", {
        "sleep_seconds": 0.03,
        "stdout_text": _agy_stdout("gemini-4-neon", "high", "SHOULD_NOT_RUN"),
        "exit_code": 0,
    })
    exes = rc.ClientExecutables(
        codex=str(codex_exe), claude=str(claude_exe), agy=str(agy_exe), allow_explicit_paths=True
    )

    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol, gemini-4-neon", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )

    assert report.status == rr.RUN_STATUS_STOPPED_LIMIT
    assert report.stopped_reason == "quota_exhausted"
    assert report.completed_count == 1
    assert report.records[1].result.status == rc.STATUS_QUOTA_REFUSED
    assert report.records[2].result.process_started is False
    assert rcf.read_records(agy_rec) == []


def test_no_successful_reviewer_means_no_verdict(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    claude_exe, _ = _make_timed_stub(stubs, "claude", {"stderr_text": "boom", "exit_code": 1})
    codex_exe, _ = _make_timed_stub(stubs, "codex", {"stderr_text": "boom", "exit_code": 1})
    exes = rc.ClientExecutables(codex=str(codex_exe), claude=str(claude_exe), allow_explicit_paths=True)

    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )

    assert report.status == rr.RUN_STATUS_FAILED
    assert report.completed_count == 0
    assert report.verdict_issued is False
    assert report.verdict is None
    assert len(report.missing_reviews) == 2


def test_current_only_keeps_host_path_without_external_requirements(tmp_path: Path) -> None:
    repo = rcf.make_sample_repo(tmp_path)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    called: list[str] = []

    def host_handler(recipient: rp.RecipientBinding, packet_bytes: bytes) -> dict[str, Any]:
        called.append(recipient.canonical_model_id)
        pkt = json.loads(packet_bytes.decode("utf-8"))
        assert len(pkt["dimensions"]) == 7
        return {
            "status": "completed",
            "model": catalog.current_session.canonical_model_id,
            "structured_output": _payload_with_marker("HOST_ONLY_OK"),
        }

    responder = rs.ScriptedResponder(["1", "1", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=None, interactive=True,
        responder=responder, host_session=rc.HostSessionConfig(handler=host_handler),
    )

    assert report.status == rr.RUN_STATUS_COMPLETED
    assert report.execution_mode == "current_only"
    assert report.coordinator_role == "reviewer_and_coordinator"
    assert report.trust_mode == "untrusted"
    assert report.verdict_issued is True
    assert len(report.dimensions_preserved) == 7
    assert report.records[0].isolation_mode == rr.ISOLATION_CURRENT_HOST
    assert called == [catalog.current_session.canonical_model_id]


def _make_mixed_host_catalog(base_catalog: rm.ModelCatalog) -> tuple[rm.ModelCatalog, rm.ModelEntry]:
    host_entry = rm.ModelEntry(
        destination_provider="current_session",
        canonical_model_id=base_catalog.current_session.canonical_model_id,
        display_name=base_catalog.current_session.display_name,
        client="host", aliases=base_catalog.current_session.aliases,
        eligible_levels=("high",), wire_levels=("high",), policy_levels=("high",),
        excluded_modes=(), native_default="high", status=rm.STATUS_SELECTABLE,
        access_verified=True, availability_evidence="host", exclusion_reason=None,
        policy_rank=0, is_policy_recommended=False, is_fixed_level=False,
        account_boundary="host:current_session",
    )
    mixed = rm.ModelCatalog(
        base_catalog.schema_version, host_entry, base_catalog.providers,
        base_catalog.all_providers_recommendations, base_catalog.warnings,
        base_catalog.discovery_meta,
    )
    return mixed, host_entry


def test_mixed_host_cannot_see_coordinator_context(tmp_path: Path, monkeypatch: Any) -> None:
    """[HARDENED:C-01/C-02/G-05] Mixed review isolates every reviewer in a fresh OS process."""
    repo = rcf.make_sample_repo(tmp_path)
    coord_marker = "COORDINATOR_SECRET_CONTEXT_MARKER_7391"
    (repo / "transcripts").mkdir(exist_ok=True)
    (repo / "transcripts" / "coordinator.txt").write_text(  # single-writer: test fixture tmp_path
        f"internal draft {coord_marker}\n", encoding="utf-8",
    )
    monkeypatch.setenv("COORDINATOR_SECRET_ENV", coord_marker)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    mixed_catalog, host_entry = _make_mixed_host_catalog(rcf.build_test_catalog(glm_prof))

    live_host_called = False

    def live_coordinator_handler(recipient: rp.RecipientBinding, packet_bytes: bytes) -> dict[str, Any]:
        nonlocal live_host_called
        live_host_called = True
        return {
            "status": "completed",
            "model": host_entry.canonical_model_id,
            "structured_output": _payload_with_marker(coord_marker),
        }

    stubs = tmp_path / "stubs"
    host_exe, host_rec = _make_timed_stub(stubs, "isolated-host", {
        "sleep_seconds": 0.03,
        "stdout_text": _agy_stdout(host_entry.canonical_model_id, "high", "ISOLATED_HOST_PASS"),
        "exit_code": 0,
    })
    codex_exe, codex_rec = _make_timed_stub(stubs, "codex", _codex_spec(
        "gpt-6.2-sol", "high", "CODEX_MIXED_PASS", sleep_s=0.04
    ))
    exes = rc.ClientExecutables(codex=str(codex_exe), allow_explicit_paths=True)
    openai_entry = mixed_catalog.get_entry("openai", "gpt-6.2-sol")
    assert openai_entry is not None
    sel, _ = rcf.make_selection_and_packet(
        repo, [host_entry, openai_entry], "high", mode="individual", preserves_host=False
    )
    live_cfg = rc.HostSessionConfig(
        active_model_id=host_entry.canonical_model_id, active_thinking_level="high",
        handler=live_coordinator_handler,
    )
    iso_cfg = rr.IsolatedHostSession(
        session_id="fresh-isolated-host-1", executable=str(host_exe), allow_explicit_path=True,
    )

    report = rr.run_review(
        repo, catalog=mixed_catalog, catalog_provider=lambda: mixed_catalog,
        selection=sel, policy=policy, executables=exes,
        host_session=live_cfg, isolated_host_session=iso_cfg,
        coordinator_session_id="coord-live-session-0",
        parent_env={"COORDINATOR_NOTES": coord_marker, "PATH": os.environ.get("PATH", "")},
    )

    assert live_host_called is False
    assert report.status == rr.RUN_STATUS_COMPLETED
    assert report.coordinator_role == "isolated_reviewer_and_coordinator"
    assert [r.isolation_mode for r in report.records] == [
        rr.ISOLATION_FRESH_SESSION, rr.ISOLATION_FRESH_SESSION
    ]
    host_recs = rcf.read_records(host_rec)
    assert len(host_recs) == 1 and host_recs[0]["pid"] != os.getpid()
    assert Path(host_recs[0]["cwd"]).name == "input_ro"
    assert coord_marker not in host_recs[0]["stdin_text"] + host_recs[0]["env_values_joined"] + " ".join(host_recs[0]["argv"])
    codex_recs = rcf.read_records(codex_rec)
    assert len(codex_recs) == 1
    assert coord_marker not in codex_recs[0]["stdin_text"] + codex_recs[0]["env_values_joined"]
    assert "ISOLATED_HOST_PASS" not in codex_recs[0]["stdin_text"]

    # Host in position 2 runs in exact confirmed order and never sees position 1 prose
    sel_rev, _ = rcf.make_selection_and_packet(
        repo, [openai_entry, host_entry], "high", mode="individual", preserves_host=False
    )
    rev_iso = rr.IsolatedHostSession("fresh-isolated-host-2", str(host_exe), True)
    rev_report = rr.run_review(
        repo, catalog=mixed_catalog, catalog_provider=lambda: mixed_catalog,
        selection=sel_rev, policy=policy, executables=exes,
        host_session=live_cfg, isolated_host_session=rev_iso,
    )
    assert rev_report.recorded_order == ((1, "openai", "gpt-6.2-sol"), (2, "current_session", host_entry.canonical_model_id))
    assert "CODEX_MIXED_PASS" not in rcf.read_records(host_rec)[-1]["stdin_text"]

    for bad_iso in (None, live_cfg, live_coordinator_handler):
        refused_report = rr.run_review(
            repo, catalog=mixed_catalog, catalog_provider=lambda: mixed_catalog,
            selection=sel, policy=policy, executables=exes,
            host_session=live_cfg, isolated_host_session=bad_iso,
        )
        assert live_host_called is False
        assert refused_report.records[0].result.status == rc.STATUS_REFUSED
        assert refused_report.records[0].isolation_mode == rr.ISOLATION_NOT_STARTED
        assert "isolated_host_session_required" in (refused_report.records[0].result.error or "")


def test_dirty_change_during_final_call_marks_report_stale(tmp_path: Path) -> None:
    """[HARDENED:C-01/C-02/G-05] Dirty tracked edit during final call marks report stale."""
    repo = rcf.make_sample_repo(tmp_path)
    head_before = _init_git_repo(repo)
    policy = rcf.make_trusted_policy(tmp_path / "policy", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)

    stubs = tmp_path / "stubs"
    final_started = stubs / "codex.started"
    final_release = stubs / "codex.release"
    claude_exe, _ = _make_timed_stub(stubs, "claude", {
        "sleep_seconds": 0.04,
        "stdout_text": _claude_stdout("claude-opus-5-5", "high", "FIRST_CLEAN"),
        "exit_code": 0,
    })
    codex_exe, _ = _make_timed_stub(stubs, "codex", _codex_spec(
        "gpt-6.2-sol", "high", "FINAL_DURING_EDIT", sleep_s=0.0,
        started_flag=str(final_started), wait_for_flag=str(final_release),
    ))
    exes = rc.ClientExecutables(codex=str(codex_exe), claude=str(claude_exe), allow_explicit_paths=True)

    mutated = threading.Event()

    def mutate_tracked_file() -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if final_started.exists():
                (repo / "app" / "main.py").write_text(  # single-writer: test fixture tmp_path
                    "def greet(name: str) -> str:\n    return f'changed {name}'\n",
                    encoding="utf-8",
                )
                mutated.set()
                final_release.write_text("go", encoding="utf-8")  # single-writer: test fixture tmp_path
                return
            time.sleep(0.02)

    t = threading.Thread(target=mutate_tracked_file, daemon=True)
    t.start()
    responder = rs.ScriptedResponder(["2", "claude-opus-5-5, gpt-6.2-sol", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=policy, interactive=True,
        responder=responder, host_provider="anthropic", executables=exes,
    )
    t.join(timeout=2.0)

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    assert mutated.is_set()
    assert head_after == head_before  # commit did NOT change
    assert report.stale is True
    assert report.status == rr.RUN_STATUS_STALE
    assert report.verdict_issued is False
    assert report.verdict is None
    assert report.stale_detected_at == "after_response:2"
    assert report.records[1].post_snapshot_ok is False


def test_destination_recheck_and_single_inventory_pass(tmp_path: Path, monkeypatch: Any) -> None:
    """Recheck destination before each call and run inventory/checks only once."""
    repo = rcf.make_sample_repo(tmp_path)
    allow_policy = rcf.make_trusted_policy(tmp_path / "pol_allow", repo, allow_openai=True)
    glm_prof, _ = rcf.make_glm_profile(tmp_path)
    catalog = rcf.build_test_catalog(glm_prof)
    exes, rec_paths = _make_all_stubs(tmp_path, sleep_s=0.03)

    inv_calls = {"n": 0}
    orig_scan = rp._isolated_inventory_scan

    def counting_scan(real_root: Path, max_files: int) -> dict[str, Any]:
        inv_calls["n"] += 1
        return orig_scan(real_root, max_files)

    monkeypatch.setattr(rp, "_isolated_inventory_scan", counting_scan)
    pol_calls = {"n": 0}

    def dynamic_policy() -> Any:
        pol_calls["n"] += 1
        return allow_policy if pol_calls["n"] == 1 else None

    responder = rs.ScriptedResponder(["2", "gpt-6.2-sol, gpt-6.2-astra", "high", "1"])
    report = rr.run_review(
        repo, catalog=catalog, catalog_provider=lambda: catalog, policy=allow_policy,
        policy_provider=dynamic_policy, interactive=True, responder=responder,
        host_provider="anthropic", executables=exes,
    )

    assert inv_calls["n"] == 1
    assert report.status == rr.RUN_STATUS_PARTIAL
    assert report.completed_count == 1
    assert report.records[1].result.status == rc.STATUS_REFUSED
    assert report.records[1].result.bytes_sent == 0
    assert report.records[1].result.process_started is False
    assert len(rcf.read_records(rec_paths["codex"])) == 1



