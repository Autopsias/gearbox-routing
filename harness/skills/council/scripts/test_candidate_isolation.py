#!/usr/bin/env python3
"""End-to-end negative test matrix for S03 boundary consolidation.

Covers:
1. Unpaired Unicode surrogates / control chars in guest summary and host_check detail,
   plus staging cleanup on final persistence failure (room never left blocked).
2. Project-local TMPDIR/TEMP/TMP isolation across build, ask, and resume for all guests.
3. Distinct staged_unverified vs staged_verified status in Python API and CLI exit code.
4. Separate simulated vs real host-probe evidence classification and production gate.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import candidate  # noqa: E402
import council  # noqa: E402
import follow  # noqa: E402
import probe_binary  # noqa: E402
import probe_s03_host  # noqa: E402
import probe_traps  # noqa: E402
import proc_runner  # noqa: E402
import providers  # noqa: E402
import room  # noqa: E402
from test_candidate import _make_build_double, _preview_digest, _setup_fixture  # noqa: E402
from test_room import _make_double, _privacy, _read_log  # noqa: E402

_ENV_RECORDING_DOUBLE_SRC = """#!{python_exe}
import json, os, sys
from pathlib import Path

cfg = json.loads({cfg_json!r})
stdin_text = sys.stdin.read()
rec = {{
    "guest": cfg["guest"],
    "cwd": os.getcwd(),
    "argv": sys.argv[1:],
    "tmpdir": os.environ.get("TMPDIR", ""),
    "temp": os.environ.get("TEMP", ""),
    "tmp": os.environ.get("TMP", ""),
    "stdin_len": len(stdin_text),
}}
with Path(cfg["log_path"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec) + "\\n")

reply = cfg["reply"]
sid = cfg.get("session_id", "iso-sid-001")
guest = cfg["guest"]
if guest == "claude":
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "model": "claude-opus-4-6", "result": reply}}))
elif guest == "codex":
    out_file = sys.argv[sys.argv.index("-o") + 1]
    Path(out_file).write_text(reply, encoding="utf-8")
    for ev in (
        {{"type": "thread.started", "thread_id": sid, "model": "gpt-6.3-astra"}},
        {{"type": "turn.started", "thread_id": sid, "turn_id": "t1"}},
        {{"type": "item.completed", "thread_id": sid, "turn_id": "t1", "item": {{"id": "i1", "type": "agent_message", "text": reply, "model": "gpt-6.3-astra"}}}},
        {{"type": "turn.completed", "thread_id": sid, "turn_id": "t1", "model": "gpt-6.3-astra"}},
    ):
        print(json.dumps(ev))
else:
    for ev in (
        {{"type": "init", "status": "OK", "conversation_id": sid}},
        {{"type": "assistant", "status": "COMPLETED", "role": "assistant", "conversation_id": sid, "model": "gemini-4-neon-high"}},
        {{"type": "result", "status": "SUCCESS", "subtype": "success", "role": "assistant", "conversation_id": sid, "model": "gemini-4-neon-high", "result": reply}},
    ):
        print(json.dumps(ev))
"""


def _make_env_double(
    tmp_path: Path, name: str, guest: str, log_path: Path, reply: str, *, session_id: str = "iso-sid-001",
) -> str:
    cfg = {"guest": guest, "log_path": str(log_path), "reply": reply, "session_id": session_id}
    script = tmp_path / f"fake_env_{name}.py"
    script.write_text(_ENV_RECORDING_DOUBLE_SRC.format(python_exe=sys.executable, cfg_json=json.dumps(cfg)), encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


def _is_outside(path_str: str, proj: Path) -> bool:
    assert path_str, "expected non-empty path"
    real_p = Path(os.path.realpath(path_str))
    real_proj = Path(os.path.realpath(str(proj)))
    return real_p != real_proj and not real_p.is_relative_to(real_proj) and not real_proj.is_relative_to(real_p)


@pytest.mark.parametrize(
    ("case_name", "raw_reply"),
    [
        (
            "surrogate_summary",
            '{"summary":"bad\\ud800summary","files":[{"path":"notes.txt","content":"status: ready\\nowner: public-fixture\\n"}]}',
        ),
        (
            "control_summary",
            json.dumps({"summary": "bad\x01summary", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]}),
        ),
        (
            "oversized_summary",
            json.dumps({"summary": "S" * 5000, "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]}),
        ),
    ],
)
def test_invalid_summary_is_rejected_cleanly_without_blocking_room(
    tmp_path: Path, case_name: str, raw_reply: str,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / f"calls_{case_name}.ndjson"
    mem_path = tmp_path / f"mem_{case_name}.json"

    # Establish discussion session first.
    ask_exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "disc-cl-77", "reply": "Initial advice"})
    follow.ask_in_room(
        f"room-{case_name}", "Give advice.", proj, ["claude"],
        _privacy(proj), state_root=state_root, executables={"claude": ask_exe},
    )

    build_exe = _make_build_double(tmp_path, case_name, "claude", log_path, raw_reply)
    digest = _preview_digest(
        f"room-{case_name}", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root,
    )
    res = candidate.build_candidate(
        f"room-{case_name}", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=build_exe,
    )
    cand = res["candidate"]
    assert res["status"] == "rejected"
    assert res["verification_status"] == "failed"
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "invalid_response"
    assert cand["staging_dir"] is None
    assert not (state_root / f"room-{case_name}" / "candidates" / cand["candidate_id"]).exists()

    # Room must NOT be blocked: follow-up on claude succeeds and keeps disc-cl-77.
    f_res = follow.follow_guest(
        f"room-{case_name}", proj, "claude", "Follow up after bad summary.",
        _privacy(proj), state_root=state_root, executable=ask_exe,
    )
    assert f_res["status"] == "ok"
    assert f_res["session_id"] == "disc-cl-77"


def test_surrogate_host_check_detail_rejected_and_persistence_failure_cleans_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "persist.ndjson"
    good_reply = json.dumps({
        "summary": "Set status ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    exe = _make_build_double(tmp_path, "hc_surr", "claude", log_path, good_reply)
    digest = _preview_digest("surr-hc-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)

    # 1. Host check returning surrogate detail must fail closed without crashing serialization.
    res = candidate.build_candidate(
        "surr-hc-room", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=exe,
        host_check=lambda _d, _p, _s: (True, "bad\ud800detail"),
    )
    assert res["status"] == "rejected"
    assert res["candidate"]["error_kind"] == "host_check_failed"
    assert not (state_root / "surr-hc-room" / "candidates" / res["candidate"]["candidate_id"]).exists()

    # 2. Failure during final room.json persistence must delete the newly staged candidate directory.
    real_write = candidate.write_room_json_atomic
    calls = [0]

    def _fail_final_write(room_dir: Path, state: dict[str, Any]) -> None:
        calls[0] += 1
        if calls[0] == 2:  # 1=in_flight pending_call, 2=final candidate persist
            raise OSError("simulated disk full during final persistence")
        real_write(room_dir, state)

    monkeypatch.setattr(candidate, "write_room_json_atomic", _fail_final_write)
    digest2 = _preview_digest("fail-write-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)
    with pytest.raises(OSError, match="simulated disk full"):
        candidate.build_candidate(
            "fail-write-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=digest2,
            state_root=state_root, executable=exe, host_check=probe_s03_host._fixture_host_check,
        )
    cands_root = state_root / "fail-write-room" / "candidates"
    assert not cands_root.exists() or list(cands_root.iterdir()) == []


@pytest.mark.parametrize("guest", ["claude", "codex", "gemini"])
def test_project_local_tmpdir_creates_zero_dirs_inside_project_during_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guest: str,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    local_tmp = proj / "local_tmp"
    local_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(local_tmp))
    monkeypatch.setenv("TEMP", str(local_tmp))
    monkeypatch.setenv("TMP", str(local_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)

    log_path = tmp_path / f"env_{guest}.ndjson"
    good_reply = json.dumps({
        "summary": "Set status ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    exe = _make_env_double(tmp_path, guest, guest, log_path, good_reply, session_id=f"build-{guest}-01")
    digest = _preview_digest(f"tmp-{guest}", proj, guest, "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        f"tmp-{guest}", proj, guest, "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=exe, host_check=probe_s03_host._fixture_host_check,
    )
    assert res["status"] == "ok"
    assert list(local_tmp.iterdir()) == []
    call = _read_log(log_path)[-1]
    assert _is_outside(call["cwd"], proj)
    assert _is_outside(call["tmpdir"], proj)
    assert _is_outside(call["temp"], proj)
    assert _is_outside(call["tmp"], proj)
    argv = call["argv"]
    if guest == "codex":
        assert _is_outside(argv[argv.index("-o") + 1], proj)
    if guest == "gemini":
        assert _is_outside(argv[argv.index("--settings") + 1], proj)


def test_project_local_tmpdir_isolated_for_ask_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    local_tmp = proj / "local_tmp"
    local_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(local_tmp))
    monkeypatch.setenv("TEMP", str(local_tmp))
    monkeypatch.setenv("TMP", str(local_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)

    log_path = tmp_path / "ask_resume_env.ndjson"
    exes = {
        "codex": _make_env_double(tmp_path, "cx_ar", "codex", log_path, "Codex reply", session_id="cx-ar-01"),
        "gemini": _make_env_double(tmp_path, "gm_ar", "gemini", log_path, "Gemini reply", session_id="gm-ar-01"),
    }
    t1 = follow.ask_in_room(
        "tmp-ask-room", "Short advice.", proj, ["codex", "gemini"],
        _privacy(proj), state_root=state_root, executables=exes,
    )
    assert t1["status"] == "ok"
    for g in ("codex", "gemini"):
        f_res = follow.follow_guest(
            "tmp-ask-room", proj, g, "Follow up.", _privacy(proj), state_root=state_root, executable=exes[g],
        )
        assert f_res["status"] == "ok"
    assert list(local_tmp.iterdir()) == []
    for call in _read_log(log_path):
        assert _is_outside(call["cwd"], proj)
        assert _is_outside(call["tmpdir"], proj)
        argv = call["argv"]
        if "-o" in argv:
            assert _is_outside(argv[argv.index("-o") + 1], proj)
        if "--settings" in argv:
            assert _is_outside(argv[argv.index("--settings") + 1], proj)


def test_unverified_staging_distinguished_from_verified_in_api_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    (proj / "app.py").write_text("x = 1\n", encoding="utf-8")
    log_path = tmp_path / "unver.ndjson"
    broken_py = json.dumps({"summary": "broken syntax", "files": [{"path": "app.py", "content": "def broken(:\n"}]})
    exe = _make_build_double(tmp_path, "unver", "claude", log_path, broken_py)
    digest = _preview_digest("unver-room", proj, "claude", "Edit app.py.", ["app.py"], _privacy(proj), state_root=state_root)

    # Without host_check, API returns staged_unverified (NEVER ok / staged_verified).
    res = candidate.build_candidate(
        "unver-room", proj, "claude", "Edit app.py.", ["app.py"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=exe, host_check=None,
    )
    assert res["status"] == "staged_unverified"
    assert res["verification_status"] == "unverified"
    assert res["candidate"]["status"] == "staged_unverified"
    assert res["candidate"]["host_check_verified"] is False
    assert Path(res["candidate"]["staging_dir"]).is_dir()

    replayed = room.replay_room("unver-room", proj, state_root=state_root)
    assert replayed["candidates"][0]["status"] == "staged_unverified"
    assert replayed["candidates"][0]["host_check_verified"] is False

    # CLI --confirm-build without a deterministic check exits 1 with status staged_unverified.
    orig_build = council.build_candidate

    def _bound_build(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["executable"] = exe
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(council, "build_candidate", _bound_build)
    cli_digest = _preview_digest("cli-unver", proj, "claude", "Edit app.py.", ["app.py"], _privacy(proj), state_root=state_root)
    rc = council.main([
        "--room", "cli-unver", "--build", "claude", "--file", "app.py",
        "--confirm-build", "--scope-digest", cli_digest,
        "--approve-brief", "--payload-clearance", providers.NON_CONFIDENTIAL_TOKEN,
        "--brief", "Edit app.py.", "--repo-root", str(proj), "--state-root", str(state_root),
    ])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["status"] == "staged_unverified"
    assert out["verification_status"] == "unverified"
    assert out["candidate"]["host_check_verified"] is False


def test_host_probe_separates_simulated_runs_from_production_acceptance(tmp_path: Path) -> None:
    head = subprocess.run(
        ["git", "-C", str(providers.REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout.strip()
    dirty_digest, _ = probe_traps.compute_dirty_manifest_digest(providers.REPO_ROOT)
    log_path = tmp_path / "sim_gate.ndjson"
    good_reply = json.dumps({
        "summary": "Set status to ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    exe = _make_build_double(tmp_path, "sim_gate", "claude", log_path, good_reply, session_id="sim-sid-999")

    # 1. Production entrypoint MUST return ok=False whenever an executable override is passed.
    prod_ok, prod_report = probe_s03_host.run_s03_host_probe(
        repo_root=providers.REPO_ROOT, expected_sha=head, expected_dirty_digest=dirty_digest,
        guest="claude", executable=exe, timeout_s=30,
    )
    assert prod_ok is False
    assert "`simulated_test_double (NON-PRODUCTION)`" in prod_report
    assert "`SIMULATED_PASS (NON-PRODUCTION)`" in prod_report
    assert "`simulated_candidate_build`" in prod_report
    assert "`real_provider_invocation`" in prod_report
    assert "`real_candidate_build`" not in prod_report
    assert "- **Overall verdict:** `PASS`" not in prod_report

    # 2. Programmatic and CLI calls refuse to write --out-md when executable override is passed.
    blocked_md = tmp_path / "blocked_results.md"
    with pytest.raises(RuntimeError, match="refusing to write evidence file"):
        probe_s03_host.run_s03_host_probe(
            repo_root=providers.REPO_ROOT, expected_sha=head, expected_dirty_digest=dirty_digest,
            guest="claude", executable=exe, timeout_s=30, out_md=blocked_md,
        )
    assert not blocked_md.exists()
    args_base = [
        sys.executable, str(SCRIPT_DIR / "probe_s03_host.py"),
        "--expected-sha", head, "--repo-root", str(providers.REPO_ROOT),
        "--executable", exe, "--timeout-s", "30",
    ]
    if dirty_digest is not None:
        args_base.extend(["--expected-dirty-digest", dirty_digest])
    p_blocked = subprocess.run(
        [*args_base, "--out-md", str(blocked_md)], capture_output=True, text=True, timeout=60, check=False,
    )
    assert p_blocked.returncode == 2
    assert not blocked_md.exists()

    # 3. CLI with --executable and no --out-md exits 1 (non-zero) with non-production verdict.
    p_sim = subprocess.run(args_base, capture_output=True, text=True, timeout=60, check=False)
    assert p_sim.returncode == 1
    assert "`SIMULATED_PASS (NON-PRODUCTION)`" in p_sim.stdout
    assert "- **Overall verdict:** `PASS`" not in p_sim.stdout


def test_resolve_safe_temp_root_never_writes_inside_project_with_uncached_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj, _ = _setup_fixture(tmp_path)
    local_tmp = proj / "local_tmp"
    local_tmp.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(local_tmp))
    monkeypatch.setenv("TEMP", str(local_tmp))
    monkeypatch.setenv("TMP", str(local_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)

    real_proj = Path(os.path.realpath(str(proj)))
    orig_open = os.open
    write_mask = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    forbidden_writes: list[str] = []

    def _spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if (flags & write_mask) != 0 and isinstance(path, (str, bytes, os.PathLike)):
            resolved = Path(os.path.realpath(os.fsdecode(path)))
            if resolved == real_proj or resolved.is_relative_to(real_proj):
                forbidden_writes.append(str(resolved))
        return orig_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", _spy_open)
    safe_root = proc_runner.resolve_safe_temp_root((proj,))
    real_safe = Path(os.path.realpath(str(safe_root)))
    assert real_safe != real_proj and not real_safe.is_relative_to(real_proj)
    with proc_runner.private_temp_dir("council-nowrite-", forbidden_roots=(proj,)) as td:
        assert _is_outside(str(td), proj)
    assert forbidden_writes == [], f"temp discovery attempted writes inside project: {forbidden_writes}"
    assert tempfile.tempdir is None


def test_build_workspace_setup_failure_leaves_guest_unblocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "ws_fail.ndjson"
    mem_path = tmp_path / "ws_mem.json"
    ask_exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "disc-cl-88", "reply": "Advice"})
    follow.ask_in_room("ws-fail-room", "Give advice.", proj, ["claude"], _privacy(proj), state_root=state_root, executables={"claude": ask_exe})
    good_reply = json.dumps({"summary": "ready", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]})
    build_exe = _make_build_double(tmp_path, "ws_ok", "claude", log_path, good_reply)
    digest = _preview_digest("ws-fail-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)

    # 1. Outer build workspace creation fails before dispatch -> no pending call left behind.
    def _fail_ws(*_a: Any, **_kw: Any) -> Any:
        raise providers.PrivacyGateError("simulated workspace setup failure")

    monkeypatch.setattr(candidate, "private_temp_dir", _fail_ws)
    with pytest.raises(providers.PrivacyGateError, match="simulated workspace setup failure"):
        candidate.build_candidate(
            "ws-fail-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=build_exe,
        )
    assert room.replay_room("ws-fail-room", proj, state_root=state_root)["pending_calls"] == {}

    # 2. Inner provider temp setup fails with PrivacyGateError before spawn -> pending call rolled back.
    monkeypatch.undo()
    monkeypatch.setattr(providers, "private_temp_dir", _fail_ws)
    with pytest.raises(providers.PrivacyGateError, match="simulated workspace setup failure"):
        candidate.build_candidate(
            "ws-fail-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=build_exe,
        )
    assert room.replay_room("ws-fail-room", proj, state_root=state_root)["pending_calls"] == {}

    # 3. Guest remains unblocked: follow-up preserves discussion session_id and subsequent build succeeds.
    monkeypatch.undo()
    f_res = follow.follow_guest("ws-fail-room", proj, "claude", "Continue.", _privacy(proj), state_root=state_root, executable=ask_exe)
    assert f_res["status"] == "ok" and f_res["session_id"] == "disc-cl-88"
    b_res = candidate.build_candidate(
        "ws-fail-room", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=build_exe, host_check=probe_s03_host._fixture_host_check,
    )
    assert b_res["status"] == "ok"


def test_host_probe_rejects_path_test_doubles_and_forged_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = subprocess.run(
        ["git", "-C", str(providers.REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout.strip()
    dirty_digest, _ = probe_traps.compute_dirty_manifest_digest(providers.REPO_ROOT)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(mode=0o700)
    log_path = tmp_path / "path_double.ndjson"
    good_reply = json.dumps({"summary": "ready", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]})
    src_exe = Path(_make_build_double(tmp_path, "path_cl", "claude", log_path, good_reply, session_id="path-fake-01"))
    fake_claude = fake_bin / "claude"
    fake_claude.write_bytes(src_exe.read_bytes())
    os.chmod(fake_claude, 0o700)

    # 1. PATH-shadowed test double MUST fail closed with executable=None (no production PASS, no out_md).
    poisoned_path = f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    monkeypatch.setenv("PATH", poisoned_path)
    blocked_md = tmp_path / "forged_prod.md"
    with pytest.raises(RuntimeError, match="forbidden|native|codesign|PATH"):
        probe_s03_host.run_s03_host_probe(
            repo_root=providers.REPO_ROOT, expected_sha=head, expected_dirty_digest=dirty_digest,
            guest="claude", executable=None, timeout_s=30, out_md=blocked_md,
        )
    assert not blocked_md.exists() and not log_path.exists()

    cli_args = [
        sys.executable, str(SCRIPT_DIR / "probe_s03_host.py"),
        "--expected-sha", head, "--repo-root", str(providers.REPO_ROOT),
        "--out-md", str(blocked_md), "--timeout-s", "30",
    ]
    if dirty_digest is not None:
        cli_args.extend(["--expected-dirty-digest", dirty_digest])
    proc = subprocess.run(cli_args, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 2 and not blocked_md.exists() and not log_path.exists()

    # 2. Relative PATH entry rejected.
    monkeypatch.chdir(fake_bin)
    with pytest.raises(RuntimeError, match="relative PATH entry"):
        probe_binary.verify_production_guest_binary("claude", repo_root=providers.REPO_ROOT, path_env=".")

    # 3. Script test double even outside forbidden roots rejected by native executable check.
    monkeypatch.setattr(probe_binary, "_forbidden_binary_roots", lambda _r: ())
    with pytest.raises(RuntimeError, match="not a native executable"):
        probe_binary.verify_production_guest_binary("claude", repo_root=providers.REPO_ROOT, path_env=str(fake_bin))

    # 4. Wrong-vendor signed native binary (e.g. /usr/bin/true as 'claude') rejected on macOS/Linux.
    true_bin = Path("/usr/bin/true")
    if true_bin.exists():
        wrong_bin = tmp_path / "wrong_vendor"
        wrong_bin.mkdir(mode=0o700)
        (wrong_bin / "claude").symlink_to(true_bin)
        with pytest.raises(RuntimeError, match="TeamIdentifier|codesign|--version"):
            probe_binary.verify_production_guest_binary("claude", repo_root=providers.REPO_ROOT, path_env=str(wrong_bin))
